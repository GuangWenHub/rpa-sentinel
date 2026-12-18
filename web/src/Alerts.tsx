import { useEffect, useState } from 'react'
import { Bell, Check, CheckCheck, ChevronRight, CircleAlert, Inbox, X } from 'lucide-react'
import { clock, day, problems, read, remember, today, type Run } from './data'
import { SystemNotifications, type useSystemNotifications } from './SystemNotifications'
import './alerts.css'

function useIds(key: string) {
  const storageKey = key + day(today)
  const [items, set] = useState<string[]>(() => read(storageKey, []))
  function append(ids: string[]) {
    const next = [...new Set([...ids, ...items])]
    remember(storageKey, next)
    set(next)
  }
  return [items, append] as const
}

// Keep delivery and read state separate from manual resolution and retry state.
export function useAlerts(systemScan: (rows: Run[]) => void, eligible: Run[]) {
  const [delivered, send] = useIds('alerted-')
  const [readIds, ack] = useIds('read-')
  const [popup, show] = useState<string[]>([])
  const unread = eligible.filter((r) => !readIds.includes(r.id))
  const close = () => show([])
  function onScan() {
    const fresh = unread.filter((r) => !delivered.includes(r.id))
    if (!fresh.length) return 0
    const ids = fresh.map((r) => r.id)
    send(ids)
    show(ids)
    systemScan(fresh)
    return ids.length
  }
  return {
    eligible,
    unread,
    onScan,
    close,
    ack,
    preview: () => show(eligible.slice(0, 2).map((r) => r.id)),
    visible: eligible.filter((r) => popup.includes(r.id)),
  }
}

type Alerts = ReturnType<typeof useAlerts>
type Props = { alerts: Alerts; open: (r: Run) => void }

function AlertLine({ r, open, unread }: { r: Run; open: (r: Run) => void; unread: boolean }) {
  return (
    <button className="alert-line" title={'打开错误摘要 · ' + r.name} onClick={() => open(r)}>
      <span className={'alert-indicator ' + (unread ? 'fresh' : '')} />
      <span className="alert-copy">
        <strong>{r.name}</strong>
        <span>
          {problems[r.problem][0]} · {problems[r.problem][1]}
        </span>
        <small>
          {clock(r.time)}　·　{r.robot}
          {r.loop ? '　·　连续异常 ' + r.streak + ' 次' : ''}
        </small>
      </span>
      <ChevronRight size={16} />
    </button>
  )
}

export function AlertCard({ alerts, open, all }: Props & { all: () => void }) {
  const [hold, set] = useState(false)
  const { visible } = alerts
  const group = visible.map((r) => r.id).join(',')
  useEffect(() => {
    if (hold || !group) return
    const timer = window.setTimeout(alerts.close, 12000)
    return () => clearTimeout(timer)
  }, [group, hold])
  if (!visible.length) return null
  return (
    <section
      className="alert-card card"
      aria-label="异常提醒"
      onMouseEnter={() => set(true)}
      onMouseLeave={() => set(false)}
      onFocus={() => set(true)}
      onBlur={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget)) set(false)
      }}
    >
      <header>
        <span>
          <CircleAlert size={18} />
          巡检发现 {visible.length} 条异常
        </span>
        <small>模拟提醒</small>
        <button className="icon-btn" title="关闭提醒，保留在通知中心" onClick={alerts.close}>
          <X size={16} />
        </button>
      </header>
      <div aria-live="polite" aria-atomic="true">
        {visible.slice(0, 2).map((r) => (
          <AlertLine key={r.id} {...{ r, open }} unread={alerts.unread.includes(r)} />
        ))}
      </div>
      <footer>
        <small>
          {visible.length > 2 ? '另有 ' + (visible.length - 2) + ' 条异常' : '点击任务查看错误摘要'}
        </small>
        <button className="link" title="查看所有需处理的异常通知" onClick={all}>
          通知中心
          <ChevronRight size={14} />
        </button>
      </footer>
    </section>
  )
}

export function AlertCenter({
  alerts,
  open,
  events,
  preview,
  handle,
  canRun,
  robotUnread,
  robotLog,
  clearRobot,
  openRobots,
  retryPending,
  system,
}: Props & {
  robotUnread: number
  robotLog: { message: string; time: number }[]
  clearRobot: () => void
  openRobots: () => void
  retryPending: Set<string>
  system: ReturnType<typeof useSystemNotifications>
  events: string[]
  preview: () => void
  handle: (r: Run, action: '无需处理' | '重试' | '已解决') => void
  canRun: boolean
}) {
  const [tab, toggle] = useState(0)
  return (
    <div className="alert-center">
      <SystemNotifications system={system} />
      <div className="views">
        <button
          title="今天符合巡检规则、尚待处理且未在重试的异常"
          aria-pressed={tab === 0}
          onClick={() => toggle(0)}
        >
          异常提醒 <span className="num">{alerts.unread.length}</span>
        </button>
        <button
          title="查看机器人的上下线和下班提醒记录"
          aria-pressed={tab === 1}
          onClick={() => {
            toggle(1)
            clearRobot()
          }}
        >
          机器人{robotUnread > 0 && <span className="num">{robotUnread}</span>}
        </button>
        <button title="最近 20 次模拟操作" aria-pressed={tab === 2} onClick={() => toggle(2)}>
          操作记录
        </button>
      </div>
      {tab === 1 ? (
        <div className="alert-robots">
          <div className="splitline alert-ops">
            <small>最近 50 条模拟提醒</small>
            <button className="link" title="管理机器人提醒和检测名单" onClick={openRobots}>
              机器人状态
            </button>
          </div>
          {robotLog.length === 0 && <div className="empty">暂无机器人提醒</div>}
          {robotLog.map((m, i) => (
            <div key={i} className="logitem">
              <small>
                {day(m.time).slice(5)} {clock(m.time).slice(0, 5)}
              </small>
              {m.message}
            </div>
          ))}
        </div>
      ) : tab === 2 ? (
        events.length ? (
          events.map((s, i) => (
            <div key={i} className="logitem">
              <Check size={16} />
              {s}
            </div>
          ))
        ) : (
          <p>暂无操作记录。</p>
        )
      ) : (
        <>
          <div className="splitline alert-ops">
            <button
              className="btn"
              title="预览右下角提醒，不请求系统通知权限"
              disabled={!alerts.eligible.length}
              onClick={preview}
            >
              <Bell size={15} />
              预览提醒
            </button>
            <button
              className="link"
              title="仅清除未读标记，不改变异常处理状态"
              disabled={!alerts.unread.length && !robotUnread}
              onClick={() => {
                clearRobot()
                alerts.ack(alerts.eligible.map((r) => r.id))
              }}
            >
              <CheckCheck size={16} />
              全部已读
            </button>
          </div>
          <small>今日需关注的待处理异常 · 已读不影响处理状态</small>
          {alerts.eligible.map((r) => (
            <div className="alert-entry" key={r.id}>
              <AlertLine {...{ r, open }} unread={alerts.unread.includes(r)} />
              <div className="actions">
                {(['重试', '无需处理', '已解决'] as const).map((action) => (
                  <button
                    key={action}
                    className="link"
                    title={action === '重试' ? '显示风险并确认模拟重试' : '将本条标为' + action}
                    disabled={action === '重试' && (!canRun || retryPending.has(r.id))}
                    onClick={() => handle(r, action)}
                  >
                    {action}
                  </button>
                ))}
              </div>
            </div>
          ))}
          {!alerts.eligible.length && (
            <div className="empty">
              <Inbox size={22} />
              暂无待处理提醒
            </div>
          )}
        </>
      )}
    </div>
  )
}
