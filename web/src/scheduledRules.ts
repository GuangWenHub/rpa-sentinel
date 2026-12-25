import { useEffect, useMemo, useRef, useState } from 'react'
import { clock, day, read, remember, today, type Run, type Retries, type Mark } from './data'
import type { ExecModel } from './ExecutionActions'
import type { useRobots } from './Robots'

import { scheduleTime, type ScheduleTime } from './scheduleTime'

export type ScheduleKind = 'again' | 'idle' | 'idle_again' | 'retry' | 'stop'
export const isIdleSchedule = (kind: ScheduleKind) => kind === 'idle' || kind === 'idle_again'
const idleLimit = 24 * 60 * 60 * 1000
export type ScheduleItem = {
  id: string
  source: Run
  kind: ScheduleKind
  created: number
  due: number
  state: 'waiting' | 'done' | 'cancelled' | 'skipped'
  note: string
}
export type MachineQueue = { online: boolean; running: number; waiting: number; stopping: number }
type Queues = Record<string, MachineQueue>
const key = 'schedule-' + day(today)
const offsetKey = key + '-offset'
export function useScheduleClock() {
  const [offset, set] = useState(() => read(offsetKey, 0))
  const advance = (minutes: number) => {
    if (!Number.isInteger(minutes) || minutes <= 0) return
    const value = offset + minutes * 60000
    set(value)
    remember(offsetKey, value)
  }
  return { offset, advance }
}

const canRepeat = (r: Run) => ['完成', '已停止', '异常'].includes(r.state)
function machineQueues(rows: Run[], retries: Retries, machines: { name: string; online: boolean }[]): Queues {
  const map: Queues = Object.fromEntries(
    machines.map((r) => [r.name, { online: r.online, running: 0, waiting: 0, stopping: 0 }]),
  )
  for (const r of rows) {
    const q = map[r.robot]
    if (!q) continue
    const status = Object.hasOwn(retries, r.id) ? retries[r.id] : r.state
    if (status === '运行中') q.running++
    if (status === '等待调度') q.waiting++
    if (status === '停止中') q.stopping++
  }
  return map
}
type Params = {
  execution: ExecModel
  runs: Run[]
  retries: Retries
  mark: (r: Run) => Mark
  robots: ReturnType<typeof useRobots>
  timer: ReturnType<typeof useScheduleClock>
  retry: (row: Run) => void
  finishRetries: (robot: string) => void
  notify: (message: string) => void
}
export function useScheduled({
  execution,
  runs,
  retries,
  mark,
  robots,
  timer,
  retry,
  finishRetries,
  notify,
}: Params) {
  const [items, set] = useState<ScheduleItem[]>(() => read(key, []))
  const [modal, show] = useState<string>()
  const [time, tick] = useState(Date.now)
  const now = time + timer.offset
  // The live helper disables demo robot *alerts*. Simulated execution and
  // scheduling still use the demo queue, never the real robot list.
  const { controller } = robots
  const { available } = execution
  const open = (r?: Run) => {
    tick(Date.now())
    show(r?.id ?? 'list')
  }
  const close = () => show(undefined)
  const row = modal && modal !== 'list' ? runs.find((r) => r.id === modal) : undefined
  const waiting = useMemo(
    () => items.filter((i) => i.state === 'waiting').sort((a, b) => a.created - b.created),
    [items],
  )
  const reserved = useMemo(() => new Set(waiting.map((i) => i.source.id)), [waiting])
  const watching = !!modal || waiting.length > 0
  const machines = controller.snapshot().list
  const queues = useMemo(
    () => (watching ? machineQueues(runs, retries, machines) : {}),
    [runs, retries, machines, watching],
  )
  useEffect(() => {
    if (!watching) return
    const wake = () => tick(Date.now())
    const unsubscribe = controller.subscribe(wake)
    document.addEventListener('visibilitychange', wake)
    // Wake for the next due item or an open dialog's minute boundary. Queue
    // updates and robot events trigger their own re-check, without polling.
    const first = Math.min(
      ...waiting
        .map((i) => (isIdleSchedule(i.kind) ? i.created + idleLimit : i.due))
        .filter((due) => due > now),
      modal ? now + 60000 - (now % 60000) : Infinity,
    )
    const handle = Number.isFinite(first)
      ? window.setTimeout(wake, Math.min(2147483647, Math.max(1, first - timer.offset - Date.now() + 2)))
      : 0
    return () => {
      window.clearTimeout(handle)
      unsubscribe()
      document.removeEventListener('visibilitychange', wake)
    }
  }, [controller, waiting, now, timer.offset, modal, watching])
  function save(next: ScheduleItem[]) {
    remember(key, next)
    set(next)
  }
  function blockedBy(r: Run) {
    if (!available) return '连接中断，恢复后才能添加'
    if (reserved.has(r.id)) return '已有未触发计划，请先在定时管理中撤销'
    if (retries[r.id] || execution.pending.has(r.id)) return '已有重试或再次执行尚未完成'
    if (mark(r) === '回收站') return '请先从回收站恢复'
    if (!canRepeat(r) && r.state !== '运行中') return '当前状态不支持定时操作'
    return ''
  }
  const retryable = (r: Run) => r.state === '异常' && !r.recovered && mark(r) === '待处理'
  function add(kind: ScheduleKind, input: ScheduleTime) {
    const created = Date.now() + timer.offset
    if (!row || blockedBy(row)) return
    if ((kind === 'idle' || kind === 'retry') && !retryable(row)) return
    if (kind === 'stop' && row.state !== '运行中') return
    if ((kind === 'again' || kind === 'idle_again') && !canRepeat(row)) return
    let due = created
    if (!isIdleSchedule(kind)) {
      const target = scheduleTime(input, created)
      if (target.issue) {
        // The clock may have crossed the chosen minute since the last render.
        tick(Date.now())
        return
      }
      due = target.due
    }
    const item: ScheduleItem = {
      id: created + '-' + row.id + '-' + items.length,
      kind,
      source: { ...row },
      created,
      due,
      state: 'waiting',
      note: '',
    }
    save([item, ...items])
    tick(Date.now())
    show('list')
  }
  function finish(id: string, state: ScheduleItem['state'], note: string) {
    save(items.map((i) => (i.id === id && i.state === 'waiting' ? { ...i, state, note } : i)))
  }
  const sent = useRef(new Set<string>())
  useEffect(() => {
    if (!waiting.length) return
    const current = Date.now() + timer.offset
    // Resolve one item per render so a newly queued retry reserves the machine
    // before another waiting item can see it as idle.
    for (const i of waiting) {
      if (sent.current.has(i.id)) continue
      const r = runs.find((x) => x.id === i.source.id)
      const skip = (why: string) => finish(i.id, 'skipped', why)
      if (!r || r.robot !== i.source.robot || r.name !== i.source.name) return skip('原执行身份已变化')
      if (retries[r.id] || execution.pending.has(r.id)) return skip('已有其他执行受理')
      if (mark(r) === '回收站') return skip('已移入回收站')
      const q = queues[r.robot]
      if ((i.kind === 'idle' || i.kind === 'retry') && !retryable(r)) return skip('异常已处理或已恢复')
      if ((i.kind === 'again' || i.kind === 'idle_again') && !canRepeat(r)) return skip('执行状态已变化')
      if (isIdleSchedule(i.kind)) {
        if (current >= i.created + idleLimit) return skip('24 小时内未确认空闲，已失效')
        if (!available || !q?.online || q.waiting + q.running + q.stopping > 0) continue
      } else {
        if (i.kind === 'stop' && r.state !== '运行中') return skip('原执行已结束或正在停止')
        if (current < i.due) continue
        if (!available || !q?.online) return skip('到点时连接不可用或机器人离线，未补发')
      }
      sent.current.add(i.id)
      let note = ''
      if (i.kind === 'idle' || i.kind === 'retry') {
        retry(r)
        note = (i.kind === 'idle' ? '队列已空' : '已到指定时间') + '，已模拟受理原异常重试 · ' + r.id
      } else {
        const result = execution.perform({ row: r, action: i.kind === 'idle_again' ? 'again' : i.kind }, true)
        if (!result) return skip('触发前状态已变更')
        note = i.kind === 'stop' ? '已模拟请求停止原执行' : '已模拟创建独立执行 ' + result
      }
      finish(i.id, 'done', clock(current) + ' · ' + note)
      notify(r.name + ' · ' + note)
      return
    }
  }, [waiting, runs, queues, available, mark, retries, execution, now])
  const free = (name: string) => {
    if (!available || !queues[name]?.online) return
    execution.finishMachine(name)
    finishRetries(name)
    tick(Date.now())
  }
  return {
    modal,
    open,
    reserved,
    props: {
      row,
      items,
      now,
      queues,
      available,
      retryBlocked: !!row && !retryable(row),
      blocked: row ? blockedBy(row) : '',
      close,
      add,
      free,
      advance: timer.advance,
      cancel: (id: string) => finish(id, 'cancelled', '已撤销，不再触发'),
    },
  }
}
export type ScheduledModel = ReturnType<typeof useScheduled>
