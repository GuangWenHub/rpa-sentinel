import { useState } from 'react'
import { CalendarClock, Clock3, FastForward, Inbox, RotateCcw, Timer, Undo2 } from 'lucide-react'
import { clock, problems, type Run } from './data'
import { isIdleSchedule, type ScheduleItem, type ScheduleKind, type MachineQueue } from './scheduledRules'
import { TimeFields, scheduleTime, stamp, type ScheduleTime } from './scheduleTime'
import './scheduled.css'

type Props = {
  row?: Run
  items: ScheduleItem[]
  now: number
  available: boolean
  queues: Record<string, MachineQueue>
  blocked: string
  retryBlocked: boolean
  close: () => void
  add: (kind: ScheduleKind, input: ScheduleTime) => void
  cancel: (id: string) => void
  advance: (minutes: number) => void
  free: (name: string) => void
}

const choices = {
  idle_again: {
    title: '空闲后再次执行',
    icon: CalendarClock,
    hint: '原机器人在线、空闲且队列为空时独立启动应用一次，24 小时后失效。',
  },
  again: {
    title: '定时再次执行',
    icon: CalendarClock,
    hint: '到点创建新执行 ID，保留原记录和处理状态。',
  },
  retry: {
    title: '定时重试',
    icon: Clock3,
    hint: '到点复核原异常并沿用原执行 ID 重试。机器人忙时排队，离线时跳过。',
  },
  idle: {
    title: '空闲后重试',
    icon: RotateCcw,
    hint: '原机器人在线且没有运行中、排队或停止中的任务时，重试原异常一次。',
  },
  stop: { title: '延时停止', icon: Timer, hint: '到点复核当前执行，仅在仍运行时请求停止。' },
}
const states = {
  waiting: ['待触发', 'blue'],
  done: ['已触发', 'green'],
  cancelled: ['已撤销', 'gray'],
  skipped: ['已跳过', 'amber'],
}
const minute = 60_000
const queued = (q: MachineQueue) => q.running + q.waiting + q.stopping
const queueText = (q?: MachineQueue) =>
  !q
    ? '连接状态待核实'
    : !q.online
      ? '机器人离线'
      : queued(q)
        ? '运行中 ' + q.running + ' · 等待调度 ' + q.waiting + ' · 停止中 ' + q.stopping
        : '在线 · 当前空闲'

function CreateSchedule({
  row,
  now,
  available,
  blocked,
  retryBlocked,
  queues,
  close,
  add,
}: Props & { row: Run }) {
  const allowed: ScheduleKind[] =
    row.state === '运行中'
      ? ['stop']
      : row.state === '异常'
        ? retryBlocked
          ? ['again', 'idle_again']
          : ['retry', 'idle', 'again', 'idle_again']
        : row.state === '已停止' || row.state === '完成'
          ? ['again', 'idle_again']
          : []
  const [kind, choose] = useState<ScheduleKind>(allowed.includes('idle') ? 'idle' : (allowed[0] ?? 'again'))
  const [input, setInput] = useState<ScheduleTime>({ delay: '10' })
  const issue = isIdleSchedule(kind) ? '' : scheduleTime(input, now).issue
  const reason =
    blocked ||
    (!available
      ? '连接不可用，恢复后再添加。'
      : !allowed.includes(kind)
        ? '当前执行状态不支持定时操作。'
        : '')
  const machine = queues[row.robot]
  return (
    <div className="scheduled-panel schedule-create">
      <div className="schedule-content">
        <section className="schedule-subject">
          <strong>{row.name}</strong>
          <span>
            {row.robot} · {row.id} · {row.state}
          </span>
          {row.state === '异常' && (
            <span>
              {problems[row.problem][0]} · {problems[row.problem][1]}
            </span>
          )}
        </section>
        {reason ? (
          <p className="schedule-error" role="alert">
            {reason}
          </p>
        ) : (
          <>
            <div className="schedule-kinds" role="group" aria-label="选择操作">
              {allowed.map((k) => {
                const { icon: Icon, title, hint } = choices[k]
                return (
                  <button
                    key={k}
                    aria-pressed={k === kind}
                    title={hint}
                    data-kind={k}
                    onClick={() => choose(k)}
                  >
                    <Icon size={16} />
                    {title}
                  </button>
                )
              })}
            </div>
            <p>{choices[kind].hint}</p>
            {isIdleSchedule(kind) ? (
              <>
                <div className="schedule-machine">
                  <b>{row.robot}</b>
                  <span>{queueText(machine)}</span>
                </div>
                <div className="schedule-target">
                  <Clock3 size={15} />
                  {machine?.online && !queued(machine)
                    ? '当前已满足空闲条件，添加后可立即触发。'
                    : '等待空闲时重新核对原执行和队列。'}
                </div>
              </>
            ) : (
              <TimeFields input={input} now={now} update={setInput} />
            )}
          </>
        )}
        <small>演示时间 {stamp(now)} · 仅在当前标签页模拟，不操作影刀。</small>
      </div>
      <footer className="actions">
        <button className="btn" title="关闭窗口，不新增计划" onClick={close}>
          取消
        </button>
        {!reason && (
          <button
            className="btn primary schedule-submit"
            disabled={!!issue}
            title={issue || '添加一次性模拟操作，触发前可在定时管理中撤销'}
            onClick={() => add(kind, input)}
          >
            添加{choices[kind].title}
          </button>
        )}
      </footer>
    </div>
  )
}

function ScheduleList({ items, now, available, queues, cancel, advance, free, close }: Props) {
  const [pendingOnly, filter] = useState(false)
  const pending = items.filter((item) => item.state === 'waiting')
  const visible = pendingOnly ? pending : [...pending, ...items.filter((item) => item.state !== 'waiting')]
  return (
    <div className="scheduled-panel schedule-manage">
      <div className="schedule-toolbar">
        <div className="schedule-clock">
          <span>
            <Clock3 size={16} />
            演示时间{' '}
            <b>
              {stamp(now)}:{clock(now).slice(-2)}
            </b>
          </span>
          <button
            className="btn"
            title="向前推进演示时钟 10 分钟，并核对所有到期操作"
            onClick={() => advance(10)}
          >
            <FastForward size={15} />
            +10 分钟
          </button>
        </div>
        <p>
          {available
            ? '仅本标签页模拟。快进会同时核对其他到期操作。已触发仅表示已受理，请到执行记录或看板查看结果。'
            : '连接中断。空闲操作会等待重连，定时操作到点跳过，可撤销待触发操作。'}
        </p>
        <div className="schedule-days">
          <button
            aria-pressed={!pendingOnly}
            title="查看全部模拟计划及处理记录"
            onClick={() => filter(false)}
          >
            全部 {items.length}
          </button>
          <button aria-pressed={pendingOnly} title="只看尚未触发的计划" onClick={() => filter(true)}>
            待触发 {pending.length}
          </button>
        </div>
      </div>
      <section className="schedule-items" aria-label="定时操作列表">
        {!visible.length && (
          <div className="schedule-empty">
            <Inbox size={28} />
            {pendingOnly ? '没有待触发的计划' : '还没有定时操作，可从执行记录里选择任务添加。'}
          </div>
        )}
        {visible.map(({ id, source, kind, state, note, created, due }) => {
          const { icon: Icon, title } = choices[kind]
          const machine = queues[source.robot]
          const waiting = state === 'waiting'
          const steps = Math.ceil((due - now) / minute)
          const canFree = available && machine?.online && !!queued(machine)
          return (
            <article key={id} className="schedule-item" data-kind={kind} data-state={state}>
              <div className="schedule-line">
                <div>
                  <Icon size={15} />
                  {title}
                </div>
                <span className={'badge ' + states[state][1]}>
                  <i />
                  {states[state][0]}
                </span>
              </div>
              <strong>{source.name}</strong>
              <p>
                {source.robot} · {source.id} · 添加于 {stamp(created)}
              </p>
              <div className="schedule-line">
                <span>
                  {isIdleSchedule(kind)
                    ? waiting
                      ? !available
                        ? '等待连接'
                        : queueText(machine)
                      : state === 'done'
                        ? '原机器人在线且空闲'
                        : '按原机器人空闲条件触发'
                    : (kind === 'stop' ? '核对 ' : '执行 ') + stamp(due) + ':' + clock(due).slice(-2)}
                </span>
                {waiting && (
                  <div className="actions">
                    {isIdleSchedule(kind) ? (
                      <button
                        className="link"
                        disabled={!canFree}
                        title={
                          !available
                            ? '等待恢复连接'
                            : !machine?.online
                              ? '请先在机器人状态页模拟上线'
                              : !queued(machine)
                                ? '机器人当前已空闲'
                                : '模拟本机在途执行和重试全部结束，核对空闲条件，不改变连接状态'
                        }
                        onClick={() => free(source.robot)}
                      >
                        模拟空闲
                      </button>
                    ) : (
                      steps > 0 && (
                        <button
                          className="link"
                          title={'演示时钟向前推进 ' + steps + ' 分钟，会同时核对其他到期计划'}
                          onClick={() => advance(steps)}
                        >
                          快进至触发
                        </button>
                      )
                    )}
                    <button
                      className="link schedule-cancel"
                      title="仅撤销这条尚未触发的模拟计划，保留原执行"
                      onClick={() => cancel(id)}
                    >
                      <Undo2 size={14} />
                      撤销计划
                    </button>
                  </div>
                )}
              </div>
              {note && <p className="schedule-note">{note}</p>}
            </article>
          )
        })}
      </section>
      <footer className="actions">
        <button className="btn" title="关闭管理窗口，不取消待触发的模拟操作" onClick={close}>
          返回执行记录
        </button>
      </footer>
    </div>
  )
}

export default function ScheduledActions(props: Props) {
  return props.row ? (
    <CreateSchedule key={props.row.id} {...props} row={props.row} />
  ) : (
    <ScheduleList {...props} />
  )
}
