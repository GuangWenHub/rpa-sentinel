import { useRef, useState } from 'react'
import { Clock3 } from 'lucide-react'

function part(t: number, unit: 'date' | 'time') {
  const d = new Date(t)
  if (!Number.isFinite(d.getTime())) return ''
  const iso = new Date(t - d.getTimezoneOffset() * 60000).toISOString()
  return unit === 'date' ? iso.slice(0, 10) : iso.slice(11, 16)
}
const day = (t: number) => part(t, 'date')
const clock = (t: number) => part(t, 'time')
export const stamp = (t: number) => day(t) + ' ' + clock(t)

export type ScheduleTime = { delay: string } | { date: string; time: string }
const minute = 60_000
export const maxMinutes = 365 * 24 * 60

// Use the last field edited as the source. Relative delays start on submission,
// whereas a local date and time always refer to the exact minute selected.
export function scheduleTime(input: ScheduleTime, now: number) {
  if ('delay' in input) {
    const delay = input.delay
    const valid = /^\d+$/.test(delay) && +delay >= 1 && +delay <= maxMinutes
    const due = valid ? now + Number(delay) * minute : NaN
    return {
      due,
      delay,
      date: valid ? day(due) : '',
      time: valid ? clock(due) : '',
      issue: valid ? '' : '请输入 1 至 525600 的整数分钟。',
    }
  }
  const { date, time } = input
  const due = new Date(date + 'T' + time + ':00').getTime()
  const issue =
    !Number.isFinite(due) || day(due) !== date || clock(due) !== time
      ? '请选择完整有效的日期和时间。'
      : due <= now
        ? '执行时间须晚于当前时间。'
        : due - now > maxMinutes * minute
          ? '执行时间应在未来 365 天内。'
          : ''
  return { due, date, time, delay: issue ? '' : String(Math.ceil((due - now) / minute)), issue }
}

export function TimeFields({
  input,
  now,
  update,
}: {
  input: ScheduleTime
  now: number
  update: (input: ScheduleTime) => void
}) {
  const { date, time, delay, issue, due } = scheduleTime(input, now)
  const dateField = useRef<HTMLInputElement>(null)
  const [specific, setSpecific] = useState(false)
  const today = day(now)
  const next = new Date(now)
  const tomorrow = day(next.setDate(next.getDate() + 1))
  const custom = specific || (date !== today && date !== tomorrow)
  const relative = 'delay' in input
  return (
    <>
      <div className="schedule-days" role="group" aria-label="日期快捷选择">
        {[
          ['今天', today],
          ['明天', tomorrow],
          ['指定日期', ''],
        ].map(([name, at]) => (
          <button
            key={name}
            aria-pressed={at ? !custom && date === at : custom}
            title={at ? '将执行日期改为 ' + at : '在下方输入具体日期'}
            onClick={() => {
              setSpecific(!at)
              if (at) update({ date: at, time })
              else dateField.current?.focus()
            }}
          >
            {name}
          </button>
        ))}
      </div>
      <div className="schedule-fields">
        <label>
          延迟分钟
          <input
            type="number"
            min="1"
            max={maxMinutes}
            step="1"
            aria-label="延迟分钟"
            aria-invalid={relative && !!issue}
            title="输入分钟数后，自动更新对应的日期和时间。最多 365 天"
            value={delay}
            onChange={(e) => {
              setSpecific(false)
              update({ delay: e.target.value })
            }}
          />
        </label>
        <label>
          执行日期
          <input
            ref={dateField}
            type="date"
            aria-label="执行日期"
            aria-invalid={!relative && !!issue}
            title="选择本地日期，自动换算剩余分钟数"
            min={today}
            max={day(now + maxMinutes * minute)}
            value={date}
            onChange={(e) => {
              setSpecific(false)
              update({ date: e.target.value, time })
            }}
          />
        </label>
        <label>
          执行时间
          <input
            type="time"
            step="60"
            aria-label="执行时间"
            aria-invalid={!relative && !!issue}
            title="指定本地时刻，剩余分钟数向上取整"
            value={time}
            onChange={(e) => update({ date, time: e.target.value })}
          />
        </label>
      </div>
      {issue ? (
        <p className="schedule-error" role="alert">
          {issue}
        </p>
      ) : (
        <div className="schedule-target" aria-live="polite">
          <Clock3 size={15} />
          {relative ? '添加后 ' + delay + ' 分钟触发 · 预计 ' + stamp(due) : '按指定时刻触发 · ' + stamp(due)}
        </div>
      )}
    </>
  )
}
