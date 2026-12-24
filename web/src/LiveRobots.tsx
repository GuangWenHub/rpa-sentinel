import { useEffect, useRef, useState } from 'react'
import {
  Bell,
  Bot,
  CircleAlert,
  History,
  Info,
  LoaderCircle,
  RefreshCw,
  RotateCcw,
  Save,
  Search,
  X,
} from 'lucide-react'
import { peek, remember } from './viewCache'
import { postLocal } from './localClient'
import './live-robots.css'

type Choice = { id: string; watch: boolean; down: boolean; up: boolean; evening: boolean }
type Robot = Choice & { name: string; online: boolean | null; status: string }
type Settings = { revision: number; enabled: boolean; windows: boolean; urgent: boolean; robots: Choice[] }
type Snapshot = Omit<Settings, 'robots'> & {
  robots: Robot[]
  updatedAt: string
  error: string
  events: { time: string; message: string }[]
}
type Request = 'read' | 'refresh' | 'save'
const options = [
  ['enabled', '开启机器人监测', '关闭网页后本机助手仍会运行'],
  ['windows', 'Windows 桌面提醒', '上下线变更和下班未上线时提醒'],
  ['urgent', '18:00 飞书加急提醒', '本人私聊 · 电话加急 · 短信加急'],
] as const
const flags = [
  ['watch', '检测名单', '控制日常上下线提醒，与下班名单独立'],
  ['down', '掉线提醒', '加入检测名单后，从在线变为离线时提醒'],
  ['up', '上线提醒', '加入检测名单后，从离线恢复在线时提醒'],
  ['evening', '下班未上线提醒', '独立名单，每天 17:00 至 18:00 每 10 分钟检查一次'],
] as const
const blank: Settings = { revision: 0, enabled: false, windows: false, urgent: false, robots: [] }
const payload = ({ revision, enabled, windows, urgent, robots }: Snapshot): Settings => ({
  revision,
  enabled,
  windows,
  urgent,
  robots: robots.map(({ id, watch, down, up, evening }) => ({ id, watch, down, up, evening })),
})
function validate(data: Snapshot) {
  if (
    !data ||
    !Number.isSafeInteger(data.revision) ||
    !Array.isArray(data.robots) ||
    !Array.isArray(data.events) ||
    typeof data.updatedAt !== 'string' ||
    typeof data.error !== 'string' ||
    options.some(([k]) => typeof data[k] !== 'boolean') ||
    data.robots.some(
      (r) =>
        !r ||
        typeof r.id !== 'string' ||
        !r.id.trim() ||
        typeof r.name !== 'string' ||
        typeof r.status !== 'string' ||
        (r.online !== null && typeof r.online !== 'boolean') ||
        flags.some(([k]) => typeof r[k] !== 'boolean'),
    ) ||
    new Set(data.robots.map((r) => r.id)).size !== data.robots.length ||
    data.events.some((e) => !e || typeof e.message !== 'string' || typeof e.time !== 'string')
  )
    throw new Error('机器人数据不完整')
}
function same(a: Settings, b: Settings) {
  if (options.some(([k]) => a[k] !== b[k]) || a.robots.length !== b.robots.length) return false
  const lookup = new Map(b.robots.map((r) => [r.id, r]))
  return a.robots.every((r) => {
    const match = lookup.get(r.id)
    return match && flags.every(([k]) => r[k] === match[k])
  })
}
// Keep local edits by stable robot ID. A refreshed status must never transfer choices to a new robot.
function merge(next: Settings, before: Settings, draft: Settings) {
  const edits = new Map(draft.robots.map((r, i) => [r.id, { v: r, base: before.robots[i] }]))
  for (const [k] of options) if (draft[k] !== before[k]) next[k] = draft[k]
  for (const r of next.robots) {
    const edit = edits.get(r.id)
    if (edit) for (const [k] of flags) if (edit.v[k] !== edit.base[k]) r[k] = edit.v[k]
  }
  return next
}
// A remount waits for an outstanding save before reading the helper again.
let ready = Promise.resolve()
function serial(action: Request | 'poll', settings: Settings) {
  const result = ready.then(() =>
    action === 'save'
      ? postLocal<Snapshot>('watch', settings)
      : postLocal<Snapshot>(
          'robots',
          action === 'refresh' ? { refresh: true } : action === 'poll' ? { poll: true } : {},
        ),
  )
  ready = result.then(
    () => undefined,
    () => undefined,
  )
  return result
}

export default function LiveRobots() {
  const [snapshot, setSnapshot] = useState<Snapshot | undefined>(() => {
    const last = peek<Snapshot>('robots', {})
    if (last) {
      try {
        validate(last)
        return last
      } catch {
        return undefined
      }
    }
  })
  const [draft, set] = useState(() => (snapshot ? payload(snapshot) : blank))
  const [pending, busy] = useState<Request>()
  const [failure, fail] = useState('')
  const [notice, note] = useState('')
  const [query, type] = useState('')
  const lock = useRef(false)
  const dialog = useRef<HTMLDialogElement>(null)
  const base = snapshot ?? blank
  const dirty = !same(draft, base)
  const [pollError, setPollError] = useState('')
  const daily = snapshot?.enabled && snapshot.robots.some((r) => r.watch)
  const closing = snapshot?.enabled && snapshot.robots.some((r) => r.evening)
  const updated = Date.parse((snapshot?.updatedAt || '').replace(' ', 'T') + '+08:00')
  const expired = daily && (!Number.isFinite(updated) || Date.now() - updated > 90000)
  const warning =
    failure ||
    pollError ||
    snapshot?.error ||
    (expired ? '日常监测超过 90 秒没有新数据，请刷新机器人或检查本机助手。' : '')
  const stale = !!(warning || !snapshot?.updatedAt)
  const frequency = daily
    ? '独立监测 · 每 30 秒'
    : closing
      ? '仅下班时段 · 每 10 分钟'
      : snapshot?.enabled
        ? '未选择检测名单 · 仅显示快照'
        : '监测已关闭 · 仅显示快照'
  const rows = snapshot?.robots ?? []
  const matches = rows
    .map((r, i) => ({ r, i }))
    .filter(({ r }) => r.name.toLowerCase().includes(query.trim().toLowerCase()))
  const online = rows.filter((r) => r.online === true).length
  const offline = rows.filter((r) => r.online === false).length
  const evening = rows.filter((_, i) => draft.robots[i].evening)
  const urgent = draft.enabled && draft.urgent && evening.length > 0
  const saveBlocked =
    !dirty || !!pending || !snapshot || !!failure || !!pollError || (draft.enabled && !!snapshot.error)
  const duplicate = new Set<string>()
  const seen = new Set<string>()
  for (const r of rows) {
    if (seen.has(r.name)) duplicate.add(r.name)
    seen.add(r.name)
  }
  const label = (r: Robot) => (duplicate.has(r.name) ? r.name + ' · ' + r.id : r.name || r.id)
  async function request(action: Request) {
    if (lock.current || (action === 'save' && saveBlocked)) return
    lock.current = true
    busy(action)
    note('')
    const saving = action === 'save'
    try {
      const next = await serial(action, draft)
      validate(next)
      setPollError('')
      const confirmed = saving && same(next, draft) && next.revision === draft.revision + 1
      remember('robots', {}, next)
      setSnapshot(next)
      set(!dirty || confirmed ? payload(next) : merge(payload(next), base, draft))
      fail(saving && !confirmed ? '保存结果与确认内容不一致。请先刷新记录，核对后再操作。' : '')
      if (confirmed) note('已核对本机监测设置')
      else if (!saving && dirty) note('已刷新，保留仍在名单中的未保存选择')
    } catch {
      if (saving) fail('保存结果待核实，其他窗口可能已修改设置。请先刷新记录并重新确认。')
      else setPollError('本机助手数据不可用。稍后会自动重试。')
    } finally {
      busy(undefined)
      lock.current = false
    }
  }
  useEffect(() => {
    void request('read')
  }, [])
  // Local-only reads. An edit during the request belongs to the same robot ID,
  // and an open confirmation must never change underneath the operator.
  useEffect(() => {
    let closed = false,
      reading = false
    const poll = async () => {
      if (document.hidden || reading || lock.current || dialog.current?.open || failure) return
      reading = true
      try {
        const next = await serial('poll', blank)
        if (closed || lock.current || dialog.current?.open) return
        validate(next)
        if (snapshot && snapshot.revision !== next.revision && dirty) {
          fail('其他窗口已修改监测设置，请先刷新记录并核对未保存选择。')
          return
        }
        setPollError('')
        remember('robots', {}, next)
        set((current) => merge(payload(next), base, current))
        setSnapshot(next)
      } catch {
        if (!closed && !lock.current) setPollError('读取本机监测快照失败，请检查助手连接。')
      } finally {
        reading = false
      }
    }
    const timer = window.setInterval(poll, 10000)
    document.addEventListener('visibilitychange', poll)
    return () => {
      closed = true
      clearInterval(timer)
      document.removeEventListener('visibilitychange', poll)
    }
  }, [snapshot, dirty, failure, pending])
  return (
    <div className="page lr-page">
      <div className="heading">
        <div>
          <h1>机器人状态</h1>
          <p>
            本机助手 · {snapshot ? frequency : '等待读取'}
            {snapshot?.updatedAt && ' · 上次更新 ' + snapshot.updatedAt}
          </p>
        </div>
        <div className="actions">
          {dirty && (
            <button
              type="button"
              className="btn"
              disabled={!!pending}
              title="放弃未保存选择，恢复助手上次返回的设置"
              onClick={() => {
                if (snapshot) set(payload(snapshot))
                note('')
              }}
            >
              <RotateCcw size={15} />
              还原
            </button>
          )}
          <button
            type="button"
            className="btn"
            aria-label="刷新机器人"
            disabled={!!pending}
            title="只读获取影刀机器人名单、状态和近期记录"
            onClick={() => void request('refresh')}
          >
            {pending === 'refresh' ? <LoaderCircle className="spin" size={16} /> : <RefreshCw size={16} />}
            刷新机器人
          </button>
          <button
            type="button"
            className="btn primary"
            disabled={saveBlocked}
            title={
              failure
                ? '请先刷新记录，核对助手状态'
                : snapshot?.error && draft.enabled
                  ? '请先恢复机器人连接，或关闭监测并保存'
                  : '预览对本机助手和真实提醒的影响'
            }
            onClick={() => dialog.current?.showModal()}
          >
            <Save size={16} />
            {pending === 'save' ? '正在保存…' : '保存监测设置'}
          </button>
        </div>
      </div>
      {warning && (
        <div className="lr-warning" role="alert">
          <CircleAlert size={17} />
          <span>{warning} 当前连接状态待核实，未将读取失败计为掉线。</span>
        </div>
      )}
      <section className="card lr-config" aria-label="本机监测设置">
        <div className="lr-toggles">
          {options.map(([k, name, hint]) => (
            <label key={k} title={hint} data-option={k}>
              <span>
                <b>{name}</b>
                <small>{hint}</small>
              </span>
              <input
                type="checkbox"
                role="switch"
                aria-label={name}
                title={hint}
                checked={draft[k]}
                disabled={!!pending || !snapshot}
                onChange={() => {
                  set({ ...draft, [k]: !draft[k] })
                  note('')
                }}
              />
            </label>
          ))}
        </div>
        <div className="lr-info">
          <Info size={15} />
          <span>页面每 10 秒读取本机快照。日常监测独立于巡检，暂停巡检或关闭网页不影响监测。</span>
          <strong role="status">{pending ? '正在处理…' : notice || (dirty ? '有未保存修改' : '')}</strong>
        </div>
      </section>
      <section className="card lr-list" aria-label="机器人检测与提醒名单">
        <div className="lr-bar">
          <div className="actions">
            <h2>机器人名单</h2>
            {!stale && (
              <>
                <span className="badge green">
                  <i />
                  {daily ? '在线' : '上次在线'} {online}
                </span>
                <span className="badge red">
                  <i />
                  {daily ? '离线' : '上次离线'} {offline}
                </span>
              </>
            )}
            {(stale || rows.length > online + offline) && (
              <span className="badge gray">
                <i />
                待核实 {stale ? rows.length : rows.length - online - offline}
              </span>
            )}
          </div>
          <label className="finder">
            <Search size={15} />
            <input
              type="search"
              aria-label="搜索机器人"
              title="按机器人名称筛选，隐藏行的选择仍会保存"
              placeholder="搜索机器人"
              value={query}
              onChange={(e) => type(e.target.value)}
            />
          </label>
        </div>
        <div className="lr-scroll">
          <div className="lr-columns lr-labels">
            <span>机器人</span>
            <span>连接状态</span>
            {flags.map(([k, text, hint]) => (
              <span key={k} title={hint}>
                {text}
              </span>
            ))}
          </div>
          {matches.map(({ r, i }) => {
            const value = draft.robots[i]
            const state = stale || r.online === null ? '待核实' : r.online ? '在线' : '离线'
            return (
              <div className="lr-columns lr-row" key={r.id} data-id={r.id}>
                <strong title={label(r)}>
                  <Bot size={17} />
                  <span>{label(r)}</span>
                </strong>
                <div className="lr-state">
                  <span className={'badge ' + (state === '待核实' ? 'gray' : r.online ? 'green' : 'red')}>
                    <i />
                    {!daily && state !== '待核实' ? '上次' + state : state}
                  </span>
                  {!stale && r.status === 'idle' && <small>空闲</small>}
                  {!stale && r.status === 'running' && <small>运行中</small>}
                  {!stale && r.online === null && (
                    <small>{r.status === 'missing' ? '本次名单未返回' : '平台状态未识别'}</small>
                  )}
                  {stale && (
                    <small>
                      {expired && !snapshot?.error && !failure && !pollError
                        ? '快照已过期'
                        : failure
                          ? '设置需核对'
                          : warning
                            ? '读取失败'
                            : '尚无快照'}
                    </small>
                  )}
                </div>
                {flags.map(([key, text, hint]) => {
                  const latent = !value.watch && (key === 'up' || key === 'down')
                  const tip = (latent ? '未加入检测名单，偏好将保留。' : '') + hint
                  return (
                    <label key={key} title={tip} className={latent ? 'lr-latent' : ''}>
                      <input
                        type="checkbox"
                        data-field={key}
                        checked={value[key]}
                        aria-label={label(r) + ' ' + text}
                        title={tip}
                        disabled={!!pending}
                        onChange={() => {
                          set({
                            ...draft,
                            robots: draft.robots.map((item) =>
                              item.id === r.id ? { ...item, [key]: !item[key] } : item,
                            ),
                          })
                          note('')
                        }}
                      />
                      <span>{text}</span>
                    </label>
                  )
                })}
              </div>
            )
          })}
          {!matches.length && (
            <p className="lr-empty">
              {pending
                ? '正在读取本机助手…'
                : rows.length
                  ? '未匹配机器人'
                  : snapshot?.updatedAt && !stale
                    ? '当前名单为空'
                    : '点击「刷新机器人」读取影刀名单'}
            </p>
          )}
        </div>
        <div className="lr-footer">
          日常检测 {draft.robots.filter((r) => r.watch).length} 台 · 下班名单 {evening.length} 台
          <span>下班名单独立生效，17:00 至 18:00 每 10 分钟检查一次。</span>
        </div>
      </section>
      <section className="card lr-events">
        <div className="lr-bar">
          <h2>
            <History size={17} />
            提醒记录
          </h2>
          <button
            type="button"
            className="link"
            title="重新读取本机助手中的监测状态和事件，不请求影刀"
            disabled={!!pending}
            onClick={() => void request('read')}
          >
            <RefreshCw size={14} />
            刷新记录
          </button>
        </div>
        <div className="lr-history">
          {!snapshot?.events.length && (
            <p className="lr-empty">{pending ? '正在读取记录…' : failure ? '记录待核实' : '暂无提醒记录'}</p>
          )}
          {snapshot?.events.map((e, i) => (
            <div key={i} className="lr-event">
              <time>{e.time}</time>
              <span>{e.message}</span>
            </div>
          ))}
        </div>
      </section>
      <dialog className="popup lr-confirm" ref={dialog} aria-label="确认保存监测设置">
        <header>
          <h2>确认保存监测设置</h2>
          <button
            className="icon-btn"
            type="button"
            title="关闭预览，不保存"
            onClick={() => dialog.current?.close()}
          >
            <X size={18} />
          </button>
        </header>
        <div className="dialogtext">
          <h3>本机助手 · {draft.enabled ? '开启监测' : '关闭监测'}</h3>
          <p>
            {draft.enabled ? '关闭网页后仍会继续检测。' : '关闭后停止监测与后续提醒，保留名单选择。'}Windows
            桌面提醒{draft.enabled && draft.windows ? '开启' : '不生效'}。
          </p>
          <div className={urgent ? 'lr-warning' : 'lr-info'}>
            {urgent ? <Bell size={17} /> : <Info size={17} />}
            <span>
              {urgent
                ? '每天 18:00 如下班名单中仍有机器人离线，将向当前已验证的飞书账号本人发送真实提醒，包含机器人私聊、电话加急和短信加急。'
                : '本次设置下不会发送 18:00 飞书加急提醒。'}
            </span>
          </div>
          <p>
            每天 17:00 至 18:00 每 10 分钟检查一次，共 7 次。下班名单共 {evening.length} 台
            {evening.length ? '，包括 ' + evening.map(label).join('、') : ''}。
          </p>
          <h3>设置变更{query.trim() ? '（含搜索隐藏项）' : ''}</h3>
          {options.map(
            ([k, text]) =>
              base[k] !== draft[k] && (
                <div className="lr-diff" key={k}>
                  {text} · {draft[k] ? '开启' : '关闭'}
                </div>
              ),
          )}
          {rows.map((r, i) => {
            const changed = flags.filter(([k]) => r[k] !== draft.robots[i][k])
            return changed.length ? (
              <div className="lr-diff" key={r.id}>
                <b>{label(r)}</b> ·{' '}
                {changed.map(([k, text]) => text + (draft.robots[i][k] ? '开启' : '关闭')).join('、')}
              </div>
            ) : null
          })}
        </div>
        <footer className="actions">
          <button
            type="button"
            className="btn"
            title="保留未保存的选择"
            onClick={() => dialog.current?.close()}
          >
            取消
          </button>
          <button
            type="button"
            className="btn primary"
            disabled={saveBlocked}
            title="保存到本机助手，按以上名单和时间生效"
            onClick={() => {
              dialog.current?.close()
              void request('save')
            }}
          >
            确认保存
          </button>
        </footer>
      </dialog>
    </div>
  )
}
