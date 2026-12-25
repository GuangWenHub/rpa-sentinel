import { useEffect, useRef, useState } from 'react'
import type { Row } from './LiveRecords'
import { CalendarClock, Clock3, RotateCcw, Timer, Undo2, X } from 'lucide-react'
import { scheduleTime, TimeFields, stamp, type ScheduleTime } from './scheduleTime'
import './scheduled.css'
import './live-actions.css'

const ops = {
  retry: {
    title: '定时重试',
    immediate: '异常重试',
    icon: Clock3,
    description: '使用影刀重试接口提交原异常。可在定时管理查看本次运行结果。',
  },
  idle: {
    title: '空闲后重试',
    immediate: '',
    icon: RotateCcw,
    description: '核实原机器人在线、空闲且无排队任务后重试一次。已空闲时可立即触发，24 小时后失效。',
  },
  idle_again: {
    title: '空闲后再次执行',
    immediate: '',
    icon: CalendarClock,
    description:
      '原机器人在线、空闲且队列为空时，用核实过的原输入独立启动该应用一次。已空闲时可立即触发，24 小时后失效。',
  },
  again: {
    title: '定时再次执行',
    immediate: '再次执行',
    icon: CalendarClock,
    description:
      '只启动这个应用，使用原机器人和可核实的原输入，按影刀 API 默认优先级与超时时间独立执行。不会重跑整个计划。',
  },
  stop: {
    title: '延时停止',
    immediate: '停止任务',
    icon: Timer,
    description: '只请求停止当前执行，不停用计划。',
  },
}
const phases = {
  waiting: '待触发',
  checking: '未提交',
  cancelled: '已撤销',
  skipped: '已跳过',
  accepted: '已受理',
  rejected: '未受理',
  unknown: '待核实',
}
type Kind = keyof typeof ops
const isIdle = (kind: Kind) => kind === 'idle' || kind === 'idle_again'
const idleKind = (action: SelectionAction) => (action === 'again' ? 'idle_again' : 'idle')
export type LiveAction = 'retry' | 'timedRetry' | 'again' | 'stop' | 'schedule' | 'schedules' | 'analyze'
type Item = {
  ticket: string
  uid: string
  kind: Kind
  machine: string
  name: string
  created: number
  due: number
  state: keyof typeof phases
  note: string
  execution?: {
    status: string
    sent?: number
    start?: number
    end?: number
    target?: string
    warning?: string
    active?: boolean
  }
}
type Result = {
  state?: Item['state']
  message: string
  summary?: string
  suggestions?: string[]
}
type Props = {
  api: <T>(route: string, body?: Record<string, unknown>) => Promise<T>
  notify: (s: string) => void
  refresh: () => void
  close: () => void
  action: LiveAction
  row?: Row
}

// Selection never contains a filter or an implicit "all". Each action receives a frozen list.
type LocalMark = Row['mark'] | '恢复'
type RemoteKind = 'retry' | 'stop' | 'again' | 'analyze'
export type SelectionAction = LocalMark | RemoteKind
export type Receipt = { id: string; mark: Row['mark']; revision: string }
export type Selection = { action: SelectionAction; rows: Row[]; epoch: number }
const remoteNames = {
  retry: '异常重试',
  again: '再次执行',
  stop: '停止任务',
  analyze: 'AI 分析',
}
const isRemote = (op: SelectionAction): op is RemoteKind => Object.hasOwn(remoteNames, op)
export const operationLabel = (op: SelectionAction) =>
  isRemote(op)
    ? remoteNames[op]
    : op === '回收站'
      ? '移入回收站'
      : op === '恢复'
        ? '恢复记录'
        : op === '待处理'
          ? '改回待处理'
          : op

export function ineligible(r: Row, op: SelectionAction, timed = false): string {
  const current = r.currentState || r.state
  if (op === '恢复') return r.mark === '回收站' ? '' : '已恢复'
  if (r.mark === '回收站') return '已回收'
  if (!isRemote(op)) return r.mark === op ? '处理状态相同' : ''
  if (!r.live) return '缺少当前执行'
  if (op === 'analyze') return r.loop ? '循环任务跳过 AI' : !r.hasIssue ? '无异常记录' : ''
  if (r.retrying) return '已在重试'
  if (op === 'stop')
    return current === '运行中' || (!timed && current === '等待调度')
      ? ''
      : timed
        ? '仅运行中可定时停止'
        : '不可停止'
  if (op === 'again') return ['完成', '异常', '已停止'].includes(current) ? '' : '执行尚未结束'
  if (r.recovered) return '已恢复'
  if (r.mark !== '待处理') return '已处理'
  return r.hasIssue && current === '异常' ? '' : '非待处理异常'
}

type Outcome = { label: string; note?: string }
type BatchReply = { state?: string; message: string; items?: Receipt[] }
const dispositions: Record<string, string> = {
  accepted: '已受理',
  waiting: '已预约',
  rejected: '未受理',
  skipped: '已跳过',
  blocked: '未执行',
  unknown: '待核实',
}
type Mode = 'now' | 'timed' | 'idle'
function TriggerMode({
  mode,
  choose,
  verb,
  idle,
  batch = false,
}: {
  mode: Mode
  choose: (v: Mode) => void
  verb: string
  idle?: 'idle' | 'idle_again'
  batch?: boolean
}) {
  return (
    <div className="schedule-kinds" role="group" aria-label={batch ? '批量触发条件' : verb + '时机'}>
      <button title={'确认后立即' + verb} aria-pressed={mode === 'now'} onClick={() => choose('now')}>
        立即{verb}
      </button>
      {idle && (
        <button title={ops[idle].description} aria-pressed={mode === 'idle'} onClick={() => choose('idle')}>
          {ops[idle].title}
        </button>
      )}
      <button
        title="按延迟分钟或指定日期、时刻执行一次"
        aria-pressed={mode === 'timed'}
        onClick={() => choose('timed')}
      >
        定时{verb}
      </button>
    </div>
  )
}

export function SelectionDialog({
  selection,
  api,
  close,
  finish,
  stale,
}: {
  selection: Selection
  api: Props['api']
  close: () => void
  finish: (saved: Receipt[]) => void
  stale: boolean
}) {
  const { rows, action: op, epoch } = selection
  const modal = useRef<HTMLDialogElement>(null)
  const halted = useRef(false)
  const sent = useRef(false)
  const [phase, change] = useState<'preview' | 'busy' | 'done'>('preview')
  const [mode, choose] = useState<Mode>('now')
  const [input, update] = useState<ScheduleTime>({ delay: '10' })
  const [now, tick] = useState(Date.now)
  const [outcomes, show] = useState(new Map<string, Outcome>())
  const [stop, requestStop] = useState(false)
  const [note, report] = useState('')
  const local = !isRemote(op),
    ai = op === 'analyze'
  const timed = mode === 'timed'
  const issue = timed ? scheduleTime(input, now).issue : ''
  const busy = phase === 'busy',
    done = phase === 'done'
  const label = operationLabel(op)
  const kind = mode === 'idle' ? idleKind(op) : op
  const eligible = rows.filter((r) => !ineligible(r, op, timed))
  const verb = op === 'retry' ? '重试' : op === 'stop' ? '停止' : label
  const title =
    mode === 'idle'
      ? ops[idleKind(op)].title
      : timed
        ? '定时' + verb
        : op === '已解决' || op === '无需处理'
          ? '标为' + label
          : label
  const description = local
    ? op === '回收站'
      ? '移入本机回收站，保留期内可恢复。'
      : op === '恢复'
        ? '恢复至回收前的处理状态。'
        : '只更新本机处理状态，保留原异常与执行记录。'
    : ai
      ? '逐条将异常信息和可用截图交给已配置的模型。仅保存分析，可能消耗模型额度。'
      : ops[mode === 'idle' ? idleKind(op) : op].description
  useEffect(() => {
    halted.current = false
    const dialog = modal.current!
    dialog.showModal()
    return () => {
      halted.current = true
      dialog.close()
    }
  }, [])
  useEffect(() => {
    if (!timed || phase !== 'preview') return
    tick(Date.now())
    const timer = window.setInterval(() => tick(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [timed, phase])
  const dismiss = () => {
    if (!busy) close()
  }
  async function submit() {
    if (sent.current || stale || !eligible.length || (timed && scheduleTime(input, Date.now()).issue)) return
    sent.current = true
    change('busy')
    const progress = new Map<string, Outcome>()
    const showResult = (row: Row, label: string, note = '') => {
      progress.set(row.id, { label, note })
      show(new Map(progress))
    }
    let saved: Receipt[] = []
    const common = { confirmed: true, batchEpoch: epoch }
    try {
      if (local) {
        const items = eligible.map(({ id, revision }) => ({ id, revision }))
        const reply = await api<BatchReply>('batch-mark', {
          ...common,
          items,
          mark: op,
        })
        if (reply.state === 'blocked') {
          report(reply.message)
          return
        }
        const result = reply.items
        if (
          !result ||
          result.length !== items.length ||
          result.some((x, i) => x.id !== items[i].id || !x.revision)
        )
          throw new Error('没有收到完整回执，请刷新核对。')
        saved = result
        for (const item of saved) progress.set(item.id, { label: '已保存', note: item.mark })
        show(new Map(progress))
      } else {
        // Keep the existing one-ticket/one-execution contract. Never auto-replay an uncertain write.
        for (const row of eligible) {
          if (halted.current) break
          showResult(row, '核对中')
          try {
            const result = await api<BatchReply>(ai ? 'analyze' : mode === 'now' ? 'action' : 'schedule', {
              ...common,
              id: row.id,
              revision: row.revision,
              ticket: crypto.randomUUID(),
              ...(!ai ? { kind, state: row.currentState || row.state } : {}),
              ...(timed ? { time: input } : {}),
            })
            const status = result.state || ''
            if (ai && !status && result.message) showResult(row, '已分析', result.message)
            else {
              const outcome = Object.hasOwn(dispositions, status) ? dispositions[status] : '待核实'
              showResult(row, outcome, result.message)
              if (outcome === '待核实' || status === 'blocked' || status === 'rejected') {
                report('已停止后续提交，请核对本条结果。')
                break
              }
            }
          } catch (err) {
            showResult(row, '待核实', (err as Error).message)
            report('本次结果未确认，未继续提交或重发。')
            break
          }
        }
      }
    } catch (err) {
      report((err as Error).message)
      for (const row of eligible) progress.set(row.id, { label: '待核实' })
      show(new Map(progress))
    } finally {
      change('done')
      finish(saved)
    }
  }
  const summary = new Map<string, number>()
  const details = rows.map((row) => {
    const skip = ineligible(row, op, timed)
    const result =
      outcomes.get(row.id) ??
      (skip
        ? { label: '已跳过', note: skip }
        : { label: done ? '未执行' : busy ? '等待中' : '待确认', note: '' })
    summary.set(result.label, (summary.get(result.label) || 0) + 1)
    return { row, result }
  })
  return (
    <dialog
      ref={modal}
      className="popup live-actions live-batch"
      aria-label={'批量' + label}
      onCancel={(e) => {
        e.preventDefault()
        dismiss()
      }}
      onClick={(e) => {
        if (e.target === modal.current) dismiss()
      }}
    >
      <section>
        <header>
          <h2>
            批量{op === '已解决' || op === '无需处理' ? '标为' + label : label} · {rows.length} 条
          </h2>
          <button className="icon-btn" title="关闭批量操作" disabled={busy} onClick={dismiss}>
            <X size={18} />
          </button>
        </header>
        <div className="scheduled-panel">
          <div className="schedule-content">
            {phase === 'preview' && !local && !ai && (
              <TriggerMode
                mode={mode}
                choose={choose}
                verb={verb}
                idle={op === 'retry' || op === 'again' ? idleKind(op) : undefined}
                batch
              />
            )}
            {phase === 'preview' && timed && <TimeFields input={input} now={now} update={update} />}
            <p>
              {phase === 'preview'
                ? description
                : title +
                  ' · ' +
                  (local ? '本机操作' : ai ? '仅保存分析' : '受理或预约后请同步核对实际执行结果。')}
            </p>
            <strong role="status">{[...summary].map(([name, n]) => name + ' ' + n).join('　')}</strong>
            {(note || (stale && phase === 'preview') || stop) && (
              <p role="alert">
                {note ||
                  (stop
                    ? '已停止后续提交，正在处理的请求不会撤回。'
                    : '列表已变化或正在刷新，请返回重新核对。')}
              </p>
            )}
            <div className="batch-items">
              {details.map(({ row: r, result }) => (
                <div key={r.id} className="batch-item">
                  <div>
                    <b title={'执行 ID ' + r.id}>{r.name || '未命名应用'}</b>
                    <small>
                      {[
                        r.robot || '未知机器人',
                        r.time
                          ? stamp(r.time) + ':' + String(new Date(r.time).getSeconds()).padStart(2, '0')
                          : '',
                        r.currentState || r.state,
                        r.hasIssue && r.mark,
                      ]
                        .filter(Boolean)
                        .join(' · ')}
                    </small>
                    {result.note && <p>{result.note}</p>}
                  </div>
                  <span data-result={result.label}>{result.label}</span>
                </div>
              ))}
            </div>
          </div>
          <footer className="actions">
            {busy ? (
              !local && (
                <button
                  className="btn"
                  disabled={stop}
                  onClick={() => {
                    halted.current = true
                    requestStop(true)
                  }}
                >
                  停止后续提交
                </button>
              )
            ) : (
              <button className="btn" onClick={dismiss}>
                {done ? '完成' : '取消'}
              </button>
            )}
            {!done && (
              <button
                className={'btn ' + (op === 'stop' || op === '回收站' ? 'la-stop' : 'primary')}
                disabled={busy || !!issue || !eligible.length || stale}
                onClick={submit}
                title={issue || '仅提交以上符合条件的勾选项'}
              >
                {busy ? '处理中…' : '确认' + title + ' ' + eligible.length + ' 条'}
              </button>
            )}
          </footer>
        </div>
      </section>
    </dialog>
  )
}

const resultColors: Record<string, string> = {
  运行成功: 'green',
  运行失败: 'red',
  已停止: 'gray',
  等待调度: 'blue',
  运行中: 'blue',
  停止中: 'amber',
}
const withSeconds = (time: number) => stamp(time) + ':' + String(new Date(time).getSeconds()).padStart(2, '0')

function ExecutionNote({ item }: { item: Item }) {
  const info = item.execution
  if (!info) return <p className="schedule-note">{item.note}</p>
  const duration = info.start && info.end ? Math.floor((info.end - info.start) / 1000) : null
  return (
    <div className="schedule-note">
      {info.sent && <span>提交 {withSeconds(info.sent)}</span>}
      {!!info.start && <span> · 开始 {withSeconds(info.start)}</span>}
      {!!info.end && <span> · 结束 {withSeconds(info.end)}</span>}
      {duration !== null && duration >= 0 && (
        <span> · 耗时 {Math.floor(duration / 60)} 分 {duration % 60} 秒</span>
      )}
      {info.target && info.target !== item.uid && <p>新执行 ID {info.target}</p>}
      {info.warning && <p role="status">{info.warning}</p>}
    </div>
  )
}

function History({
  api,
  refresh,
  notify,
}: {
  api: Props['api']
  refresh: Props['refresh']
  notify: Props['notify']
}) {
  const [items, setItems] = useState<Item[]>()
  const [problem, report] = useState('')
  const [busy, wait] = useState(false)
  const [generation, reload] = useState(0)
  const [syncing, setSyncing] = useState(false)
  useEffect(() => {
    let live = true
    let timer: number
    async function load(check: boolean) {
      if (!live) return
      if (document.hidden) {
        timer = window.setTimeout(() => void load(true), 15000)
        return
      }
      setSyncing(true)
      try {
        const response = await api<{ items: Item[] }>('schedules', { refresh: check })
        if (!live) return
        setItems(response.items)
        report('')
        // Render local evidence first. Only check unresolved submissions on demand.
        if (!check && response.items.some((i) => i.execution?.active)) {
          timer = window.setTimeout(() => void load(true), 0)
        } else if (response.items.some((i) => i.execution?.active || i.state === 'waiting')) {
          timer = window.setTimeout(() => void load(true), 15000)
        }
      } catch (e) {
        if (live) {
          report((e as Error).message)
          timer = window.setTimeout(() => void load(true), 15000)
        }
      } finally {
        if (live) setSyncing(false)
      }
    }
    void load(generation > 0)
    return () => {
      live = false
      window.clearTimeout(timer)
    }
  }, [generation])
  async function cancel(ticket: string) {
    wait(true)
    try {
      const response = await api<Result>('cancel-schedule', {
        ticket,
        confirmed: true,
      })
      notify(response.message)
      refresh()
      reload((v) => v + 1)
    } catch (e) {
      report((e as Error).message)
    } finally {
      wait(false)
    }
  }
  return (
    <>
      <div className="schedule-toolbar">
        <div className="schedule-line">
          <strong>待触发 {items?.filter((i) => i.state === 'waiting').length ?? '—'}</strong>
          <button
            className="btn"
            title="读取最新预约，核对尚未结束的执行。不会重试任务"
            disabled={syncing || busy}
            onClick={() => reload((v) => v + 1)}
          >
            {syncing ? '核对中…' : '刷新运行状态'}
          </button>
        </div>
        <p>
          最近 150 条操作，待触发项优先。已受理表示影刀已接收请求。窗口可见时每 15 秒更新未完成项。
        </p>
        {problem && <p role="alert">{problem}</p>}
      </div>
      <section className="schedule-items" aria-label="正式操作记录">
        {items?.map((i) => {
          const scheduled = isIdle(i.kind) || i.created !== i.due
          const op = ops[i.kind]
          return (
            <article key={i.ticket} className="schedule-item" data-kind={i.kind} data-state={i.state}>
              <div className="schedule-line">
                <div>
                  <op.icon size={15} />
                  {scheduled ? op.title : op.immediate}
                </div>
                <div className="schedule-results">
                  <span
                    className={
                      'badge ' +
                      (i.state === 'waiting'
                        ? 'blue'
                        : i.state === 'accepted' || i.state === 'cancelled'
                          ? 'gray'
                          : 'amber')
                    }
                  >
                    {phases[i.state]}
                  </span>
                  {i.execution && (
                    <span className={'badge ' + (resultColors[i.execution.status] || 'amber')}>
                      {i.execution.status}
                    </span>
                  )}
                </div>
              </div>
              <strong>{i.name}</strong>
              <p>
                {i.machine} · {i.uid}
              </p>
              <div className="schedule-line">
                <span>
                  添加于 {stamp(i.created)}
                  {scheduled && !isIdle(i.kind) ? ' · 预约 ' + stamp(i.due) : ''}
                </span>
                {i.state === 'waiting' && (
                  <button
                    className="link schedule-cancel"
                    title="仅撤销尚未触发的操作，保留原执行"
                    disabled={busy}
                    onClick={() => void cancel(i.ticket)}
                  >
                    <Undo2 size={14} />
                    撤销计划
                  </button>
                )}
              </div>
              <ExecutionNote item={i} />
            </article>
          )
        })}
        {!problem && !items?.length && (
          <div className="schedule-empty">{items ? '暂无执行操作' : '正在读取…'}</div>
        )}
      </section>
    </>
  )
}

export function LiveActions({ api, action, row, refresh, notify, close }: Props) {
  const modal = useRef<HTMLDialogElement>(null)
  const [now, setNow] = useState(Date.now)
  const [ticket] = useState(() => crypto.randomUUID())
  const [busy, wait] = useState(false)
  const [problem, report] = useState('')
  const [result, show] = useState<Result>()
  const [input, setInput] = useState<ScheduleTime>({ delay: '10' })
  const retrying = action === 'retry' || action === 'timedRetry'
  const [mode, setMode] = useState<Mode>(action === 'timedRetry' ? 'idle' : 'now')
  const selectable = retrying || action === 'again'
  const scheduling = action === 'schedule' || (selectable && mode !== 'now')
  const analysis = action === 'analyze'
  const history = action === 'schedules'
  const current = row?.currentState || row?.state
  const kinds: Kind[] =
    current === '运行中'
      ? ['stop']
      : row && !ineligible(row, 'retry')
        ? ['retry', 'idle', 'again', 'idle_again']
        : ['again', 'idle_again']
  const [chosen, choose] = useState<Kind>(kinds.includes('idle') ? 'idle' : kinds[0])
  const direct = action === 'again' ? 'again' : 'retry'
  const kind: Kind = selectable
    ? mode === 'idle'
      ? idleKind(direct)
      : direct
    : action === 'stop'
      ? 'stop'
      : chosen
  const timed = scheduling && !isIdle(kind)
  const issue = timed ? scheduleTime(input, now).issue : ''
  const title = history
    ? '定时管理'
    : analysis
      ? 'AI 分析'
      : selectable
        ? ops[direct].immediate
        : scheduling
          ? '定时与条件操作'
          : ops[kind].immediate
  const label = analysis
    ? '确认分析'
    : scheduling
      ? '添加' + ops[kind].title
      : '确认' + (kind === 'retry' ? '重试' : title)
  useEffect(() => {
    const el = modal.current!
    el.showModal()
    return () => el.close()
  }, [])
  useEffect(() => {
    if (!timed) return
    setNow(Date.now())
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [timed])
  async function submit() {
    if (!row || busy || result || issue) return
    wait(true)
    report('')
    try {
      const value = await api<Result>(analysis ? 'analyze' : scheduling ? 'schedule' : 'action', {
        id: row.id,
        revision: row.revision,
        ticket,
        confirmed: true,
        ...(!analysis ? { kind, state: current } : {}),
        ...(timed ? { time: input } : {}),
      })
      show(value)
      refresh()
      if (value.state === 'waiting') {
        notify(value.message)
        close()
      }
    } catch (e) {
      report((e as Error).message)
    } finally {
      wait(false)
    }
  }
  const dismiss = () => {
    if (!busy) close()
  }
  return (
    <dialog
      ref={modal}
      className="popup live-actions"
      aria-label={title}
      onCancel={(e) => {
        e.preventDefault()
        dismiss()
      }}
      onClick={(e) => {
        if (e.target === modal.current) dismiss()
      }}
    >
      <section>
        <header>
          <h2>{title}</h2>
          <button className="icon-btn" title="关闭本次操作窗口" disabled={busy} onClick={dismiss}>
            <X size={19} />
          </button>
        </header>
        <div className={'scheduled-panel ' + (history ? 'schedule-manage' : 'schedule-create')}>
          {history ? (
            <History api={api} notify={notify} refresh={refresh} />
          ) : (
            row && (
              <div className="schedule-content">
                <section className="schedule-subject">
                  <strong>{row.name}</strong>
                  <span>
                    {row.robot} · {row.id} · {current}
                  </span>
                  {row.summary && <span>{row.summary}</span>}
                </section>
                {result ? (
                  <div className="la-result" role="status">
                    <strong>{result.message}</strong>
                    {result.summary && <p>{result.summary}</p>}
                    {result.suggestions?.map((s, i) => (
                      <p key={i}>
                        {i + 1}. {s}
                      </p>
                    ))}
                  </div>
                ) : busy ? (
                  <p role="status">
                    {analysis ? '正在分析，请等待模型返回。' : '正在核对原执行与提交结果，请勿重复操作。'}
                  </p>
                ) : (
                  <>
                    {selectable && (
                      <TriggerMode
                        mode={mode}
                        choose={(value) => {
                          report('')
                          setMode(value)
                        }}
                        verb={retrying ? '重试' : '再次执行'}
                        idle={idleKind(direct)}
                      />
                    )}
                    {action === 'schedule' && (
                      <div className="schedule-kinds" role="group" aria-label="选择操作">
                        {kinds.map((k) => {
                          const op = ops[k]
                          return (
                            <button
                              key={k}
                              title={op.description}
                              data-kind={k}
                              aria-pressed={kind === k}
                              onClick={() => choose(k)}
                            >
                              <op.icon size={16} />
                              {op.title}
                            </button>
                          )
                        })}
                      </div>
                    )}
                    <p>
                      {analysis
                        ? '使用已配置的模型分析本条错误和可用截图。仅保存分析结果，不执行重试。'
                        : timed && kind === 'retry'
                          ? '预约重试原异常一次。到点核对执行状态，不等待机器人空闲。'
                          : timed && kind === 'stop'
                            ? '到点重新核对，仅在当前执行仍运行时请求停止。'
                            : ops[kind].description}
                    </p>
                    {timed && (
                      <>
                        <TimeFields input={input} now={now} update={setInput} />
                        <small>本机时间 {stamp(now)} · 影刀连接中断、机器人离线或原执行已变化时跳过。</small>
                      </>
                    )}
                    {problem && <p role="alert">{problem}</p>}
                  </>
                )}
              </div>
            )
          )}
          <footer className="actions">
            <button className="btn" title="关闭窗口，不改变已有操作" disabled={busy} onClick={dismiss}>
              {history || result ? '关闭' : '取消'}
            </button>
            {!history && !result && row && (
              <button
                disabled={busy || !!issue}
                className={'btn schedule-submit ' + (kind === 'stop' ? 'la-stop' : 'primary')}
                title={
                  issue ||
                  (analysis
                    ? '将异常证据提交给已配置的 AI 后端'
                    : scheduling
                      ? '交给本机哨兵执行一次，触发前可撤销'
                      : '向影刀提交这次真实操作')
                }
                onClick={() => void submit()}
              >
                {busy ? '处理中…' : label}
              </button>
            )}
          </footer>
        </div>
      </section>
    </dialog>
  )
}
