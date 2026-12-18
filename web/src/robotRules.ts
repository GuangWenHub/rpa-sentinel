// The robot preview has its own clock. It never reads, changes or infers robot status from a real connection.
const minute = 60_000
const period = 10 * minute
export const afterWork = (now: number) => new Date(now).setHours(17, 0, 0, 0)
export const lastCheck = (now: number) => new Date(now).setHours(18, 0, 0, 0)
const midnight = (now: number) => new Date(now).setHours(24, 0, 0, 0)
const currentSlot = (now: number) => Math.floor(now / period) * period
const shortTime = (time: number) => {
  const d = new Date(time)
  return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0')
}

export type Flag = 'watch' | 'down' | 'up' | 'evening'
type Robot = Record<Flag, boolean> & { name: string; online: boolean; changed: number }
export type Action =
  | { type: 'tick' | 'evening' | 'final' | 'advance' | 'midnight' | 'resume' }
  | { type: 'flip'; name: string }
  | { type: 'setting'; name: string; flag: Flag }
export type State = {
  offset: number
  now: number
  checked: number
  list: Robot[]
  log: { time: number; message: string }[]
}

export function createState(names: string[], real: number): State {
  const now = new Date(real).setHours(16, 50, 0, 0)
  return {
    now,
    offset: now - real,
    checked: currentSlot(now),
    list: names.map((name, i) => ({
      name,
      online: name !== 'bot6',
      changed: now - (18 + 37 * i) * minute,
      watch: name !== 'bot6',
      down: true,
      up: true,
      evening: name === 'bot1' || name === 'bot6',
    })),
    log: [],
  }
}

export function nextCheck(now: number) {
  if (now < afterWork(now)) return afterWork(now)
  if (now >= lastCheck(now)) return afterWork(midnight(now))
  return currentSlot(now) + period
}

export function move(state: State, action: Action, real: number, available: boolean) {
  const live = Math.max(state.now, real + state.offset)
  let now = live
  if (action.type === 'advance') now += period
  if (action.type === 'midnight') now = midnight(live)
  if (action.type === 'evening') now = Math.max(live, afterWork(live))
  if (action.type === 'final') now = Math.max(live, lastCheck(live))
  const slot = currentSlot(now)
  const alerts: State['log'] = []
  let list = state.list

  // At most one combined notification per wall-clock slot. Missed slots, stale states
  // and previous-day reminders are never replayed on reconnect or after a long sleep.
  const end = lastCheck(now)
  // Allow normal timer drift in the 18:00 minute, but never escalate late upon waking.
  if (
    available &&
    action.type !== 'resume' &&
    slot > state.checked &&
    slot >= afterWork(now) &&
    now < end + minute
  ) {
    const offline = list.filter((r) => r.evening && !r.online).map((r) => r.name)
    if (offline.length) {
      const urgent = slot === end ? ' · 飞书电话 + 短信加急（对象为本人，模拟未发送）' : ''
      alerts.push({ time: slot, message: shortTime(slot) + ' 下班未上线 · ' + offline.join('、') + urgent })
    }
  }
  if (action.type === 'setting') {
    list = list.map((r) => (r.name !== action.name ? r : { ...r, [action.flag]: !r[action.flag] }))
  } else if (action.type === 'flip' && available) {
    list = list.map((r) => {
      if (r.name !== action.name) return r
      if (r.watch && (r.online ? r.down : r.up)) {
        alerts.push({ time: now, message: r.name + (r.online ? ' 已掉线' : ' 已上线') })
      }
      return { ...r, online: !r.online, changed: now }
    })
  }
  const next: State = {
    now,
    offset: now - real,
    checked: Math.max(slot, state.checked),
    list,
    log: alerts.length ? [...alerts.slice().reverse(), ...state.log].slice(0, 50) : state.log,
  }
  return { next, alerts }
}
