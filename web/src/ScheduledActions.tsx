import { useState } from 'react'
import {
  AlertTriangle,
  CalendarClock,
  Clock3,
  FastForward,
  Inbox,
  RotateCcw,
  Timer,
  Undo2,
} from 'lucide-react'
import { clock, day, problems, type Run } from './data'
import type { ScheduleItem, ScheduleKind, MachineQueue } from './scheduledRules'
import './scheduled.css'

type Props = {
  row?: Run
  items: ScheduleItem[]
  now: number
  available: boolean
  queues: Record<string, MachineQueue>
  blocked: string
  idleBlocked: boolean
  close: () => void
  add: (kind: ScheduleKind, due: number) => void
  cancel: (id: string) => void
  advance: (minutes: number) => void
  free: (name: string) => void
}

const choices = {
  again: {
    title: '定时再次执行',
    icon: CalendarClock,
    hint: '指定时间创建一次独立执行，保留原记录和处理状态。',
  },
  idle: {
    title: '空闲后重试',
    icon: RotateCcw,
    hint: '原机器人在线且没有运行中、排队或停止中的任务时，重试原异常一次。',
  },
  stop: { title: '延时停止', icon: Timer, hint: '从确认时起计时，到点仅在本次执行仍处于运行中时停止。' },
}
const states = {
  waiting: ['待触发', 'blue'],
  done: ['已触发', 'green'],
  cancelled: ['已撤销', 'gray'],
  skipped: ['已跳过', 'amber'],
}
const minute = 60_000
const stamp = (at: number) => day(at) + ' ' + clock(at).slice(0, 5)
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
  idleBlocked,
  queues,
  close,
  add,
}: Props & { row: Run }) {
  const allowed: ScheduleKind[] =
    row.state === '运行中'
      ? ['stop']
      : row.state === '异常'
        ? idleBlocked
          ? ['again']
          : ['idle', 'again']
        : row.state === '已停止' || row.state === '完成'
          ? ['again']
          : []
  const [kind, choose] = useState<ScheduleKind>(allowed[0] ?? 'again')
  const [date, setDate] = useState(() => day(now + 10 * minute))
  const [time, setTime] = useState(() => clock(now + 10 * minute).slice(0, 5))
  const [specific, setSpecific] = useState(false)
  const [delay, setDelay] = useState('10')
  const [confirmed, consent] = useState(false)
  const today = day(now)
  const next = new Date(now)
  const tomorrow = day(next.setDate(next.getDate() + 1))
  const custom = specific || (date !== today && date !== tomorrow)
  const when = new Date(date + 'T' + time + ':00').getTime()
  const validDate = Number.isFinite(when) && stamp(when) === date + ' ' + time
  const validDelay = /^\d+$/.test(delay) && +delay >= 1 && +delay <= 525600
  const issue =
    kind === 'again'
      ? !validDate
        ? '请选择完整有效的日期和时间。'
        : when <= now
          ? '执行时间须晚于当前演示时间。'
          : ''
      : kind === 'stop' && !validDelay
        ? '请输入 1 至 525600 的整数分钟。'
        : ''
  const due = kind === 'idle' ? now : kind === 'stop' ? now + Number(delay) * minute : when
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
                    onClick={() => {
                      if (k !== kind) {
                        choose(k)
                        consent(false)
                      }
                    }}
                  >
                    <Icon size={16} />
                    {title}
                  </button>
                )
              })}
            </div>
            <p>{choices[kind].hint}</p>
            {kind === 'again' ? (
              <div className="schedule-fields">
                <div className="schedule-days" role="group" aria-label="日期快捷选择">
                  {[
                    ['今天', today],
                    ['明天', tomorrow],
                    ['指定日期', ''],
                  ].map(([name, at]) => (
                    <button
                      key={name}
                      aria-pressed={at ? !custom && date === at : custom}
                      title={at ? '将执行日期改为 ' + at : '按本地日历选择具体日期'}
                      onClick={() => {
                        setSpecific(!at)
                        if (at) setDate(at)
                        consent(false)
                      }}
                    >
                      {name}
                    </button>
                  ))}
                </div>
                {custom && (
                  <label>
                    执行日期
                    <input
                      type="date"
                      aria-label="执行日期"
                      title="本地日期，可选今天或之后的日期"
                      min={today}
                      value={date}
                      onChange={(e) => {
                        setDate(e.target.value)
                        consent(false)
                      }}
                    />
                  </label>
                )}
                <label>
                  执行时间
                  <input
                    type="time"
                    step="60"
                    aria-label="执行时间"
                    title="选择一次性执行的小时和分钟"
                    value={time}
                    onChange={(e) => {
                      setTime(e.target.value)
                      consent(false)
                    }}
                  />
                </label>
              </div>
            ) : kind === 'stop' ? (
              <div className="schedule-fields">
                <label>
                  延迟
                  <input
                    type="number"
                    min="1"
                    max="525600"
                    step="1"
                    aria-label="延迟分钟"
                    title="从确认时开始等待的整数分钟数，最多 365 天"
                    value={delay}
                    onChange={(e) => {
                      setDelay(e.target.value)
                      consent(false)
                    }}
                  />
                  分钟
                </label>
              </div>
            ) : (
              <div className="schedule-machine">
                <b>{row.robot}</b>
                <span>{queueText(machine)}</span>
              </div>
            )}
            {issue ? (
              <p className="schedule-error" role="alert">
                {issue}
              </p>
            ) : (
              <div className="schedule-target">
                <Clock3 size={15} />
                {kind === 'idle'
                  ? machine?.online && !queued(machine)
                    ? '当前已满足空闲条件，确认后可能立即重试。'
                    : '等待空闲时重新核对原异常和队列。'
                  : (kind === 'stop' ? '预计核对 ' : '计划执行 ') +
                    stamp(due) +
                    (kind === 'stop' ? ':' + clock(due).slice(-2) : '')}
              </div>
            )}
            <section className="schedule-risk">
              <div>
                <AlertTriangle size={16} />
                {kind === 'stop'
                  ? '停止可能中断写入，已提交的数据不会撤销。若执行提前结束则跳过。'
                  : kind === 'idle'
                    ? '重试可能重复提交数据。请核对上次处理进度和机器人状态，确认后满足条件即触发。'
                    : '再次执行会生成新执行 ID，可能重复提交数据。请先核对业务是否已完成。'}
              </div>
              <label>
                <input
                  type="checkbox"
                  title="确认已核对任务、触发条件及操作风险，之后仍需点击确认添加"
                  aria-label="我已了解操作风险"
                  checked={confirmed}
                  disabled={!!issue}
                  onChange={(e) => consent(e.target.checked)}
                />
                我已了解操作风险
              </label>
            </section>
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
            disabled={!confirmed || !!issue}
            title={
              issue || (!confirmed ? '请先确认操作风险' : '添加一次性模拟操作，触发前可在定时管理中撤销')
            }
            onClick={() => add(kind, due)}
          >
            确认添加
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
            : '连接中断。空闲重试会等待重连，定时执行和延时停止到点跳过，可撤销待触发操作。'}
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
                  {kind === 'idle'
                    ? waiting
                      ? !available
                        ? '等待连接'
                        : queueText(machine)
                      : '原机器人在线且空闲'
                    : (kind === 'stop' ? '核对 ' : '执行 ') +
                      stamp(due) +
                      (kind === 'stop' ? ':' + clock(due).slice(-2) : '')}
                </span>
                {waiting && (
                  <div className="actions">
                    {kind === 'idle' ? (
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
