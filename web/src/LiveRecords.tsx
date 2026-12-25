import { peek, remember, usePreference } from './viewCache'
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import {
  ArrowUpDown,
  History,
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
import {
  LiveActions,
  SelectionDialog,
  ineligible,
  operationLabel,
  type LiveAction,
  type Receipt,
  type Selection,
  type SelectionAction,
} from './LiveActions'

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
  failureCount?: number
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
export type Shared = {
  notify: (message: string) => void
  refresh: () => void
  revision: number
  openPlans: () => void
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
    if (!route) {
      set(undefined)
      return
    }
    let active = true
    busy(true)
    fail('')
    const wait = setTimeout(
      () =>
        api<T>(route, JSON.parse(key))
          .then(
            (v) => {
              if (active) {
                remember(route, JSON.parse(key), v)
                set({ key, value: v })
              }
            },
            (e) => {
              if (active) {
                fail(e.message)
              }
            },
          )
          .finally(() => {
            if (active) busy(false)
          }),
      route === 'records' && body.q ? 150 : 0,
    )
    return () => {
      clearTimeout(wait)
      active = false
    }
  }, [key, revision, route])
  return {
    data: route ? (response?.key === key ? response.value : peek<T>(route, body)) : undefined,
    error,
    pending,
  }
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
type Failure = {
  id: string
  time: number
  timeKind: 'start' | 'end' | 'trigger' | 'seen' | ''
  start?: number
  end?: number
  robot?: string
  summary?: string
  otherSummaries?: string[]
  picture?: string
  issue?: boolean
}
type Timeline = {
  events: Failure[]
  recovery?: { id: string; time: number } | null
}
const stamp = (t: number) => (t ? day(t) + ' ' + clock(t) : '时间未记录')
const timeLabel = {
  start: '开始',
  end: '结束',
  trigger: '触发',
  seen: '发现',
  '': '',
}

type ReadImage = (id: string, picture: string) => Promise<string>

function EvidenceImage({
  id,
  picture,
  read,
  zoom,
  retry,
  defer = false,
}: {
  id: string
  picture: string
  read: ReadImage
  zoom?: () => void
  retry: () => void
  defer?: boolean
}) {
  const [image, set] = useState('')
  const [error, fail] = useState(false)
  const [attempt, repeat] = useState(0)
  const host = useRef<HTMLDivElement>(null)
  useEffect(() => {
    let active = true
    const load = () => {
      read(id, picture).then(
        (value) => {
          if (active) set(value)
        },
        () => {
          if (active) fail(true)
        },
      )
    }
    let observer: IntersectionObserver | undefined
    if (defer && host.current && typeof IntersectionObserver !== 'undefined') {
      observer = new IntersectionObserver(
        ([entry]) => {
          if (!active || !entry.isIntersecting) return
          observer?.disconnect()
          load()
        },
        { rootMargin: '400px' },
      )
      observer.observe(host.current)
    } else load()
    return () => {
      active = false
      observer?.disconnect()
    }
  }, [id, picture, read, attempt, defer])
  return (
    <div ref={host} className={zoom ? 'trace-shot' : 'live-zoom'}>
      {error ? (
        <button
          className="link"
          onClick={() => {
            retry()
            fail(false)
            set('')
            repeat(attempt + 1)
          }}
        >
          截图读取失败，重新加载
        </button>
      ) : !image ? (
        <p role="status">正在读取截图…</p>
      ) : zoom ? (
        <button className="trace-preview" title="点击查看本次异常原图" onClick={zoom}>
          <img src={image} alt="本次异常截图" onError={() => fail(true)} />
          <span>
            <ImageIcon size={13} /> 放大
          </span>
        </button>
      ) : (
        <img src={image} alt="异常截图原图" onError={() => fail(true)} />
      )}
    </div>
  )
}

function FailureHistory({
  row,
  revision,
  preview,
}: {
  row: Row
  revision: number
  preview: (id: string, picture: string, defer?: boolean) => ReactNode
}) {
  const [oldest, changeOrder] = useState(false)
  const [version, reload] = useState(0)
  const [result, set] = useState<Timeline>()
  const [error, fail] = useState(false)
  useEffect(() => {
    let active = true
    fail(false)
    api<Timeline>('timeline', { id: row.id }).then(
      (v) => {
        if (active) set(v)
      },
      () => {
        if (active) fail(true)
      },
    )
    return () => {
      active = false
    }
  }, [row.id, revision, version])
  const items = result?.events ?? []
  const indices = items.map((_, i) => i)
  if (!oldest) indices.reverse()
  const success = result?.recovery
  const recovery = success && (
    <li className="trace-success">
      <span>已核实执行完成</span>
      <time>{stamp(success.time)}</time>
      <small>执行 ID　{success.id}</small>
    </li>
  )
  return (
    <section className="live-trace" aria-label="异常历程">
      <div className="trace-heading">
        <h3>
          <History size={17} /> 异常历程 {result && <b>{items.length} 次</b>}
        </h3>
        {items.length > 1 && (
          <button
            className="link"
            title={oldest ? '改为最近的异常在前' : '从首次记录开始查看'}
            onClick={() => changeOrder(!oldest)}
          >
            <ArrowUpDown size={14} />
            {oldest ? '最早在前' : '最新在前'}
          </button>
        )}
      </div>
      {error && (
        <div role="alert" className="trace-error">
          历程读取失败{result ? '，保留上次结果' : ''}
          <button className="link" title="重新读取本机异常历程" onClick={() => reload(version + 1)}>
            重新读取
          </button>
        </div>
      )}
      {!result && !error && <small role="status">正在读取关联记录…</small>}
      {!items.length && (
        <>
          {row.summary && <div className="errorSummary">{row.summary}</div>}
          {row.hasScreenshot && (result || error) && preview(row.id, 'original')}
          {result && <small>本机暂无可核实的关联异常。</small>}
        </>
      )}
      {!!items.length && (
        <>
          <ol>
            {!oldest && recovery}
            {indices.map((i) => {
              const item = items[i]
              const duration =
                item.end && item.start && item.end > item.start
                  ? Math.floor((item.end - item.start) / 1000)
                  : 0
              return (
                <li
                  key={[item.id, item.time, i].join('/')}
                  className={i === items.length - 1 ? 'trace-latest' : ''}
                >
                  <div className="trace-meta">
                    <b>{i ? '第 ' + (i + 1) + ' 次异常' : '首次记录'}</b>
                    <time>
                      {stamp(item.time)} {timeLabel[item.timeKind]}
                    </time>
                  </div>
                  <div className="trace-summary">
                    {item.summary || (item.issue ? '子任务未执行' : '未留存本次错误摘要')}
                  </div>
                  {!!item.otherSummaries?.length && (
                    <details className="trace-notes">
                      <summary title="查看同一执行时段返回的其他错误描述，不另外计次">
                        同次记录的其他摘要 · {item.otherSummaries.length}
                      </summary>
                      {item.otherSummaries.map((text, n) => (
                        <p key={n}>{text}</p>
                      ))}
                    </details>
                  )}
                  {item.picture && preview(item.id, item.picture, items.length > 4)}
                  <div className="trace-extra">
                    <span>{item.robot || '机器人未记录'}</span>
                    {!!duration && (
                      <span>
                        耗时 {Math.floor(duration / 60)} 分 {duration % 60} 秒
                      </span>
                    )}
                    <span title={item.id}>
                      {item.id === row.id ? '当前执行' : '关联执行'} · {item.id}
                    </span>
                  </div>
                </li>
              )
            })}
            {oldest && recovery}
          </ol>
          <small>仅显示本机已记录的异常。重复同步不重复计次，历史记录可能不完整。</small>
        </>
      )}
    </section>
  )
}

function Detail({
  row,
  close,
  notify,
  analyze,
  revision,
  showImage,
}: {
  row: Row
  close: () => void
  notify: Shared['notify']
  analyze: () => void
  revision: number
  showImage: boolean
}) {
  const [image, set] = useState(showImage ? { id: row.id, picture: 'original' } : undefined)
  // Share the fetch between preview and zoom only while this detail is open.
  const cache = useRef(new Map<string, Promise<string>>())
  const [read] = useState<ReadImage>(() => (id: string, picture: string) => {
    const key = id + '/' + picture
    let request = cache.current.get(key)
    if (!request) {
      request = api<{ image: string }>('screenshot', {
        id,
        picture: picture === 'original' ? '' : picture,
      }).then((response) => response.image)
      cache.current.set(key, request)
    }
    return request
  })
  function photo(id: string, picture: string, zoom?: () => void, defer = false) {
    const key = id + '/' + picture
    return (
      <EvidenceImage
        key={key}
        id={id}
        picture={picture}
        read={read}
        zoom={zoom}
        defer={defer}
        retry={() => cache.current.delete(key)}
      />
    )
  }
  const trace = !!(
    row.hasScreenshot ||
    row.failureCount ||
    row.hasIssue ||
    row.failureTime ||
    row.state === '异常' ||
    row.summary
  )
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
        <div className="trace-source">
          触发于 {stamp(row.time)} · 执行 ID　{row.id}
        </div>
        {trace && (
          <FailureHistory
            row={row}
            revision={revision}
            preview={(id, picture, defer) => photo(id, picture, () => set({ id, picture }), defer)}
          />
        )}
        {row.hasIssue && (
          <section className="trace-ai">
            <h3>原异常的 AI 分析</h3>
            <p>{row.ai || '暂无已保存的分析结果'}</p>
            {!row.loop && row.live && row.mark !== '回收站' && (
              <button
                className="btn"
                title="分析当前记录的原始错误与截图，不分析整条重试链"
                onClick={analyze}
              >
                分析原始异常
              </button>
            )}
          </section>
        )}
      </div>
    </Dialog>
  )
  return (
    <>
      {detail}
      {image && (
        <Dialog title="异常截图" close={() => set(undefined)} wide>
          {photo(image.id, image.picture)}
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
const sameRow = (a: Row, b: Row) =>
  a.id === b.id &&
  a.revision === b.revision &&
  a.name === b.name &&
  a.robot === b.robot &&
  a.time === b.time &&
  a.state === b.state &&
  a.currentState === b.currentState &&
  a.retrying === b.retrying &&
  a.live === b.live &&
  a.recovered === b.recovered &&
  a.loop === b.loop &&
  a.mark === b.mark &&
  a.summary === b.summary &&
  a.hasScreenshot === b.hasScreenshot &&
  a.failureCount === b.failureCount &&
  a.hasIssue === b.hasIssue
export function RecordList({
  runs = false,
  epoch = 0,
  initial = {},
  revision,
  notify,
  refresh,
  openPlans,
  compact,
  job,
  sync,
}: Shared & {
  runs?: boolean
  epoch?: number
  initial?: Filter
  compact?: Row[]
  job?: string
  sync?: () => void
}) {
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
  const [hidden, setColumns] = usePreference<string[]>(runs ? 'runColumns' : 'issueColumns', [])
  const list = useQuery<Model>(compact ? '' : 'records', { ...query, limit }, revision)
  const rows = compact ?? list.data?.rows ?? [],
    total = list.data?.total || 0
  const update = (patch: Partial<Query>) => set((q) => ({ ...q, offset: 0, ...patch }))
  useEffect(() => {
    if (!compact && !list.pending && !list.error && list.data && query.offset && query.offset >= total) {
      set((q) => ({
        ...q,
        offset: Math.max(0, Math.ceil(total / limit) - 1) * limit,
      }))
    }
  }, [compact, list.pending, list.error, list.data, total, query.offset])
  const recycle = query.view === 'recycle'
  const [choice, selectRows] = useState<Row[]>([])
  const [selection, review] = useState<Selection>()
  const selected = rows.filter((r) => choice.some((item) => sameRow(item, r)))
  const locked = !!pending || list.pending || !!list.error
  const all = !!rows.length && rows.length === selected.length
  const options: SelectionAction[] = runs
    ? ['retry', 'stop', 'again']
    : recycle
      ? ['恢复']
      : ['已解决', '无需处理', '待处理', 'retry', 'analyze', '回收站']
  useEffect(() => selectRows([]), [query, epoch])
  useEffect(() => {
    if (list.data && !list.pending && choice.length !== selected.length) selectRows(selected)
  }, [list.data, list.pending, choice.length, selected.length])
  function finishBatch(receipts: Receipt[]) {
    if (receipts.length && selection) {
      const changes: Change[] = []
      for (const receipt of receipts) {
        const row = selection.rows.find((r) => r.id === receipt.id)
        if (row && row.mark !== '回收站' && receipt.mark !== '回收站') {
          changes.push({ row: { ...row, ...receipt }, to: row.mark })
        }
      }
      undo(
        changes.length
          ? [...back, ...changes].slice(-100)
          : back.filter((v) => !receipts.some((x) => x.id === v.row.id)),
      )
      redo([])
    }
    selectRows([])
    refresh()
  }
  const started = runs && query.byFailure ? '异常时间' : '触发时间'
  const labels = [started, '机器人', runs ? '运行耗时' : '最新异常摘要', runs ? '运行状态' : '处理状态']
  const visible = (i: number) => !!compact || !hidden.includes(String(i))
  const cols = [
    compact ? '' : '22px',
    'minmax(150px,1.1fr)',
    visible(0) ? '114px' : '',
    visible(2) ? (runs ? '96px' : 'minmax(160px,1.4fr)') : '',
    visible(3) ? '92px' : '',
    compact ? '64px' : recycle ? '112px' : '268px',
  ].join(' ')
  const style = {
    gridTemplateColumns: cols,
    minWidth:
      (compact ? 675 : 150 + (recycle ? 112 : 268) + 32 + 22 + 16) +
      (visible(0) ? 122 : 0) +
      (visible(2) ? (runs ? 104 : 168) : 0) +
      (visible(3) ? 100 : 0),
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
      const change = {
        row: { ...r, mark: result.mark, revision: result.revision },
        to: r.mark,
      }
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
      const { changed } = await api<{ changed: number }>('ignore-loops', {
        revision: loops?.revision,
      })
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
    const checked = selected.some((item) => item.id === r.id)
    const canRetry = !ineligible(r, 'retry')
    const canRepeat = !ineligible(r, 'again')
    const canStop = !ineligible(r, 'stop')
    return (
      <div
        key={r.id}
        data-execution={r.id}
        data-selected={checked || undefined}
        style={style}
        className={
          'live-grid live-entry' +
          (!runs && !compact && ['已解决', '无需处理'].includes(r.mark) ? ' live-muted' : '')
        }
      >
        {!compact && (
          <input
            type="checkbox"
            className="live-pick"
            aria-label={'选择 ' + r.name + ' · ' + r.robot + ' · ' + clock(r.time)}
            title="勾选这条记录"
            disabled={locked}
            checked={checked}
            onChange={() =>
              selectRows(checked ? selected.filter((item) => item.id !== r.id) : [...selected, r])
            }
          />
        )}
        <div className="live-name">
          <span>
            <button className="live-title" title={r.name} onClick={() => show(r)}>
              {r.name || '未命名应用'}
            </button>
            <button className="icon-btn" title="复制任务名称" onClick={() => copy(r.name, notify)}>
              <Copy size={13} />
            </button>
          </span>
          <div className="live-entry-meta">
            <small>
              {[
                visible(1) ? r.robot || '未知机器人' : '',
                r.advanced ? '高级任务' : r.loop ? '循环任务' : '',
                r.recovered ? '已恢复' : '',
              ]
                .filter(Boolean)
                .join(' · ')}
            </small>
            {!!r.failureCount && (
              <button className="trace-link" title="查看关联执行的全部异常历程" onClick={() => show(r)}>
                <History size={13} />
                异常 {r.failureCount} 次
              </button>
            )}
          </div>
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
              {r.hasScreenshot && (r.failureCount ?? 1) === 1 && (
                <button
                  title="查看首次异常截图"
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
              <button disabled={!canStop} title="停止当前执行" onClick={() => action('stop', r)}>
                停止
              </button>
              <button disabled={!canRetry} title="重试原异常执行" onClick={() => action('retry', r)}>
                异常重试
              </button>
              <button disabled={!canRepeat} title="立即、定时或原机器人空闲后独立运行原应用一次" onClick={() => action('again', r)}>
                再次执行
              </button>
              <button
                disabled={!(canRepeat || (canStop && current === '运行中'))}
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
              <button disabled={!canRetry} title="重试原异常执行" onClick={() => action('retry', r)}>
                重试
              </button>
              <button
                disabled={!canRetry}
                title="定时重试（默认空闲后重试）"
                aria-label="定时重试"
                onClick={() => action('timedRetry', r)}
              >
                <Timer size={15} />
              </button>
              <button
                disabled={!!ineligible(r, 'analyze')}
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
      {!compact && (
        <input
          className="live-pick"
          type="checkbox"
          aria-label="全选本页"
          title="仅全选当前页，翻页或改变筛选后清空"
          disabled={locked || !rows.length}
          checked={all}
          ref={(el) => {
            if (el) el.indeterminate = selected.length > 0 && !all
          }}
          onChange={() => selectRows(all ? [] : rows)}
        />
      )}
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
              <p>{runs ? '按执行 ID 核对影刀记录' : '点击异常次数，查看关联执行历程'}</p>
            </div>
            <div className="actions">
              <button
                className="btn schedule-open"
                title="查看定时和条件操作的记录，撤销未触发项"
                onClick={() => action('schedules')}
              >
                <Timer size={16} />
                定时管理
              </button>
              {!runs && (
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
                    disabled={!!pending || !!selected.length}
                    title={
                      selected.length
                        ? '请先清空勾选，此入口处理全部日期'
                        : '预览所有日期的待处理循环异常，包括未达阈值记录'
                    }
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
          {list.error && list.data && (
            <div className="connection-bar" role="alert">
              刷新失败，保留上次记录 · {list.error}
            </div>
          )}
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
                      update({
                        view: id,
                        mark: '',
                        id: undefined,
                        date: id === 'recycle' ? '' : query.date,
                      })
                    }
                  >
                    {label}
                  </button>
                ))}
                <button title="前往计划页连接影刀，再返回点击同步，核对跨执行 ID 的重试" onClick={openPlans}>
                  连接插件核对重试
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
                onChange={(e) =>
                  update({
                    date: e.target.value,
                    slot: undefined,
                    byFailure: false,
                  })
                }
              />
              <button
                className="link"
                onClick={() =>
                  update({
                    date: query.date ? '' : today(),
                    slot: undefined,
                    byFailure: false,
                  })
                }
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
                      ? {
                          state: e.target.value,
                          slot: undefined,
                          byFailure: false,
                        }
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
            {!!selected.length && (
              <div className="live-bulk" role="group" aria-label="本页批量操作">
                <strong>已选 {selected.length} 条</strong>
                {options.map((op) => {
                  const count = selected.filter((r) => !ineligible(r, op)).length
                  return (
                    <button
                      key={op}
                      className="btn"
                      data-op={op}
                      disabled={!count || locked}
                      title={count ? '预览本页符合条件的 ' + count + ' 条记录' : '所选记录均不符合操作条件'}
                      onClick={() => review({ rows: selected, action: op, epoch })}
                    >
                      {operationLabel(op)}
                      {count !== selected.length && count > 0 ? ' ' + count : ''}
                    </button>
                  )
                })}
                <button className="link" title="取消勾选本页全部记录" onClick={() => selectRows([])}>
                  清空选择
                </button>
              </div>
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
      {selection && (
        <SelectionDialog
          selection={selection}
          api={api}
          close={() => review(undefined)}
          finish={finishBatch}
          stale={
            locked ||
            epoch !== selection.epoch ||
            !selection.rows.every((r) => rows.some((v) => sameRow(r, v)))
          }
        />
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
          row={rows.find((r) => r.id === detail.id) ?? detail}
          revision={revision}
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
