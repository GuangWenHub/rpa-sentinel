import { useEffect, useRef, useState } from 'react'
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
type Result = { state?: Item['state']; message: string; summary?: string; suggestions?: string[] }
type Props = {
  api: <T>(route: string, body?: Record<string, unknown>) => Promise<T>
  notify: (s: string) => void
  refresh: () => void
  close: () => void
  action: LiveAction
  row?: {
    id: string
    name: string
    robot: string
    state: string
    currentState?: string
    hasIssue?: boolean
    recovered?: boolean
    mark: string
    revision: string
    summary: string
  }
}

type Mode = 'now' | 'idle' | 'timed'

function RetryMode({ mode, choose }: { mode: Mode; choose: (mode: Mode) => void }) {
  return (
    <div className="schedule-kinds" role="group" aria-label="重试时机">
      <button title="确认后立即重试" aria-pressed={mode === 'now'} onClick={() => choose('now')}>
        立即重试
      </button>
      <button title={ops.idle.description} aria-pressed={mode === 'idle'} onClick={() => choose('idle')}>
        空闲后重试
      </button>
      <button title="按延迟分钟或指定时刻重试" aria-pressed={mode === 'timed'} onClick={() => choose('timed')}>
        定时重试
      </button>
    </div>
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
      const response = await api<Result>('cancel-schedule', { ticket, confirmed: true })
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
          const scheduled = i.kind === 'idle' || i.created !== i.due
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
                  {scheduled && i.kind !== 'idle' ? ' · 预约 ' + stamp(i.due) : ''}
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
  const scheduling = action === 'schedule' || (retrying && mode !== 'now')
  const analysis = action === 'analyze'
  const history = action === 'schedules'
  const current = row?.currentState || row?.state
  const kinds: Kind[] =
    current === '运行中'
      ? ['stop']
      : current === '异常' && row?.mark === '待处理' && row.hasIssue !== false && !row.recovered
        ? ['retry', 'idle', 'again']
        : ['again']
  const [chosen, choose] = useState<Kind>(kinds.includes('idle') ? 'idle' : kinds[0])
  const kind: Kind = retrying
    ? mode === 'idle'
      ? 'idle'
      : 'retry'
    : action === 'schedule' || analysis || history
      ? chosen
      : action
  const timed = scheduling && kind !== 'idle'
  const issue = timed ? scheduleTime(input, now).issue : ''
  const title = history
    ? '定时管理'
    : analysis
      ? 'AI 分析'
      : retrying
        ? '异常重试'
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
                    {retrying && (
                      <RetryMode
                        mode={mode}
                        choose={(value) => {
                          report('')
                          setMode(value)
                        }}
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
