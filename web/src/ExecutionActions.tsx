import { useEffect, useMemo, useState } from 'react'
import { Play, RotateCcw, Square } from 'lucide-react'
import { day, demoTime, read, remember, today, type Run } from './data'

type Action = 'stop' | 'again'
type Request = { row: Run; action: Action }
type Repeated = { source: string; row: Run; created: number }
type State = { extra: Repeated[]; stops: Record<string, number>; serial: number; finished?: string[] }
const key = 'operations-' + day(today)

function projectedState(entry: Repeated, now: number): Run['state'] {
  const elapsed = now - entry.created
  return elapsed < 1800 ? '等待调度' : elapsed < 11500 ? '运行中' : '完成'
}
function canStop(row: Run) {
  return row.state === '等待调度' || row.state === '运行中'
}
function canRepeat(row: Run) {
  return row.state === '完成' || row.state === '异常' || row.state === '已停止'
}

export function useExecutionActions(
  base: Run[],
  available: boolean,
  notify: (message: string) => void,
  offset = 0,
) {
  const [request, ask] = useState<Request>()
  const [ops, save] = useState<State>(() => read(key, { extra: [], stops: {}, serial: 0 }))
  const [time, tick] = useState(Date.now)
  const now = time + offset
  useEffect(() => {
    tick(Date.now())
  }, [offset, available])
  // Re-read only at the next simulated phase change. A reload retains pending operations.
  useEffect(() => {
    if (!available) return
    const due = Object.values(ops.stops).map((t) => t + 1400)
    for (const { created } of ops.extra) due.push(created + 1800, created + 11500)
    const next = due.filter((t) => t > now).sort((a, b) => a - b)[0]
    if (!next) return
    const timer = window.setTimeout(() => tick(Date.now()), Math.max(1, next - offset - Date.now() + 5))
    return () => clearTimeout(timer)
  }, [available, ops, time, offset])
  const { rows, pending } = useMemo(() => {
    if (!ops.finished?.length && !ops.extra.length && !Object.keys(ops.stops).length)
      return { rows: base, pending: new Set<string>() }
    const project = (row: Run): Run => {
      if (ops.finished?.includes(row.id))
        return { ...row, state: ops.stops[row.id] || row.state === '停止中' ? '已停止' : '完成' }
      const at = ops.stops[row.id]
      return at ? { ...row, state: now - at < 1400 ? '停止中' : '已停止' } : row
    }
    const pending = new Set<string>()
    const extra = ops.extra.map((entry) => {
      const row = project({
        ...entry.row,
        state: projectedState(entry, now),
        duration: Math.max(
          0,
          Math.min(9, Math.floor(((ops.stops[entry.row.id] || now) - entry.created - 1800) / 1000)),
        ),
      })
      if (!canRepeat(row)) pending.add(entry.source)
      return row
    })
    return { rows: [...extra, ...base.map(project)], pending }
  }, [base, time, offset, ops, available])
  function finishMachine(robot: string) {
    const finished = rows
      .filter((r) => r.robot === robot && (canStop(r) || r.state === '停止中'))
      .map((r) => r.id)
    if (!finished.length) return
    const next = { ...ops, finished: [...(ops.finished || []), ...finished] }
    remember(key, next)
    save(next)
  }
  function submit() {
    if (!request) return
    ask(undefined)
    perform(request)
  }
  function perform(request: Request, scheduled = false) {
    const row = rows.find((v) => v.id === request.row.id)
    const stop = request.action === 'stop'
    if (!available || !row || (stop ? !canStop(row) : !canRepeat(row) || pending.has(row.id))) {
      notify('状态已变化，请重新核对执行记录')
      return
    }
    const at = Date.now() + offset
    if (stop && row.id.startsWith('DEMO-')) {
      const entry = ops.extra.find((e) => e.row.id === row.id)
      if (!entry || projectedState(entry, at) === '完成') {
        tick(Date.now())
        notify('该次模拟执行已结束，无需停止')
        return
      }
    }
    const serial = ops.serial + 1
    const extra: Repeated = {
      source: row.id,
      created: at,
      row: {
        ...row,
        id: 'DEMO-' + serial,
        time: scheduled ? at : demoTime,
        state: '等待调度',
        recovered: false,
        duration: 0,
        streak: 0,
      },
    }
    const next = stop
      ? { ...ops, stops: { ...ops.stops, [row.id]: at } }
      : { ...ops, serial, extra: [extra, ...ops.extra] }
    remember(key, next)
    save(next)
    tick(Date.now())
    if (!scheduled)
      notify(
        stop ? '模拟停止请求已受理，等待确认终态' : '已创建独立模拟执行 ' + extra.row.id + '，保留原记录',
      )
    return stop ? row.id : extra.row.id
  }
  return { rows, pending, submit, request, ask, available, perform, finishMachine }
}
export type ExecModel = ReturnType<typeof useExecutionActions>

export function ExecutionActions({
  row,
  model,
  active,
  archived,
  reserved,
  retry,
}: {
  row: Run
  model: ExecModel
  active: boolean
  archived: boolean
  reserved: boolean
  retry: () => void
}) {
  const offline = !model.available
  const busy = model.pending.has(row.id)
  const reason = reserved
    ? '已有定时操作，先撤销或等待触发'
    : offline
      ? '连接不可用'
      : active
        ? '已在重试'
        : busy
          ? '已有再次执行未结束'
          : ''
  return (
    <>
      <button
        className="op stop"
        disabled={offline || !canStop(row)}
        title={
          offline ? '连接不可用' : canStop(row) ? '停止这次执行，需确认' : '只可停止等待调度或运行中的执行'
        }
        onClick={() => model.ask({ row, action: 'stop' })}
      >
        <Square size={13} />
        停止任务
      </button>
      <button
        className="op row-retry"
        disabled={!!reason || archived || row.state !== '异常'}
        title={
          reason ||
          (archived
            ? '请先从回收站恢复'
            : row.state === '异常'
              ? '对原异常执行发起重试，需确认'
              : '仅异常记录允许重试')
        }
        onClick={retry}
      >
        <RotateCcw size={14} />
        {active ? '重试中' : '异常重试'}
      </button>
      <button
        className="op again"
        disabled={!!reason || !canRepeat(row)}
        title={reason || (canRepeat(row) ? '创建独立的新执行，原记录和处理状态不变' : '等待本次执行结束')}
        onClick={() => model.ask({ row, action: 'again' })}
      >
        <Play size={13} />
        再次执行
      </button>
    </>
  )
}
export function ExecutionPrompt({ model }: { model: ExecModel }) {
  if (!model.request) return null
  const { row, action } = model.request
  const stop = action === 'stop'
  return (
    <div className="dialogtext">
      <b>{row.name}</b>
      <p>
        {row.robot} · {row.id} · {row.state}
      </p>
      <p>
        {stop
          ? '只停止这一次执行。已完成的业务操作不会撤销，请确认不会影响后续步骤。'
          : '将以新执行 ID 独立运行，可能重复提交业务数据。原记录不会加入重试链，也不会自动标为已解决。'}
      </p>
      <p>仅在离线预览中模拟，不会操作影刀。</p>
      <div className="actions">
        <button className="btn" title="保留原状态" onClick={() => model.ask(undefined)}>
          取消
        </button>
        <button
          className="btn primary"
          disabled={!model.available}
          title="仅改变本标签页模拟执行"
          onClick={model.submit}
        >
          {stop ? '确认模拟停止' : '确认模拟再次执行'}
        </button>
      </div>
    </div>
  )
}
