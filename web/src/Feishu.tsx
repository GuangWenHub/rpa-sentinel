import { useState } from 'react'
import {
  CalendarDays,
  ChevronLeft,
  ChevronRight,
  CircleAlert,
  Info,
  LoaderCircle,
  RefreshCw,
  UserRound,
} from 'lucide-react'
import './feishu.css'

type Shift = '上班' | '休息' | '未知'
export type FeishuModel = {
  data?: {
    version: string
    name: string
    avatar: string
    month: string
    days: Record<string, Shift>
    calendar: string
    error: string
  }
  cached?: boolean
  pending: boolean
  check: (month: string) => void
  connected: boolean
}

const beijingDay = () => new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10)
const validMonth = (month?: string) => !!month && /^20\d{2}-(0[1-9]|1[0-2])$/.test(month)
const fileHelp =
  '当前为离线预览。请通过项目中的「启动新版巡检控制台.vbs」打开，再检测飞书 CLI 版本、本人头像和排班。'

function status({ connected, pending, data, cached }: FeishuModel) {
  if (!connected) return '未连接本机服务'
  if (pending) return '检测中'
  if (!data) return '待检测'
  if (data.error) return '检测失败'
  return cached ? '上次检测' : '已连接'
}

function Status({ model }: { model: FeishuModel }) {
  return (
    <span role="status" className="fs-status" data-state={status(model)}>
      {status(model)}
    </span>
  )
}

function CheckButton({ model, month, open }: { model: FeishuModel; month: string; open?: () => void }) {
  const { connected, check, pending } = model
  return (
    <button
      type="button"
      className={open ? 'link' : 'btn primary'}
      aria-label="检测飞书连接"
      disabled={pending || (!connected && !open)}
      title={connected ? '只读检测飞书 CLI 版本、登录身份和 ' + month + ' 排班' : fileHelp}
      onClick={() => {
        if (connected) check(month)
        else open?.()
      }}
    >
      {pending ? <LoaderCircle className="spin" size={15} /> : <RefreshCw size={15} />}
      {pending ? '检测中…' : '检测飞书连接'}
    </button>
  )
}

export function FeishuQuick({ model, open }: { model: FeishuModel; open: () => void }) {
  return (
    <div className="fs-quick">
      <div className="fs-tools">
        <Status model={model} />
        {model.connected && model.data?.version && <small>CLI {model.data.version}</small>}
        <CheckButton model={model} month={beijingDay().slice(0, 7)} open={open} />
        <button type="button" className="link" title="打开飞书连接，查看月度排班和检测详情" onClick={open}>
          <CalendarDays size={15} />
          查看排班日历
        </button>
      </div>
      {model.connected && !model.pending && model.data?.error && (
        <p className="fs-warning" role="alert">
          {model.data.error}
        </p>
      )}
    </div>
  )
}

function Account({ name, avatar }: { name: string; avatar: string }) {
  const [failed, setFailed] = useState(false)
  const picture = !failed && /^data:image\/(?:png|jpeg|webp|gif);base64,/i.test(avatar)
  return (
    <div className="fs-account">
      <span
        className="fs-avatar"
        role="img"
        aria-label={picture ? '飞书头像' : '未获取飞书头像'}
        title={picture ? '飞书头像' : '未获取飞书头像，显示占位图'}
      >
        {picture ? (
          <img src={avatar} alt="" onError={() => setFailed(true)} />
        ) : name ? (
          Array.from(name)[0]
        ) : (
          <UserRound size={21} />
        )}
      </span>
      <div>
        <small>飞书账号</small>
        <strong title={name || '尚未读取本人显示名'}>{name || '未获取显示名'}</strong>
      </div>
    </div>
  )
}

function shiftMonth(month: string, delta: number) {
  const date = new Date(month + '-01T00:00:00Z')
  date.setUTCMonth(date.getUTCMonth() + delta)
  return date.toISOString().slice(0, 7)
}

function monthCells(month: string, example: boolean, days?: Record<string, Shift>) {
  const first = new Date(month + '-01T00:00:00Z')
  const offset = (first.getUTCDay() + 6) % 7
  const last = new Date(Date.UTC(first.getUTCFullYear(), first.getUTCMonth() + 1, 0)).getUTCDate()
  return Array.from({ length: Math.ceil((offset + last) / 7) * 7 }, (_, i) => {
    const n = i - offset + 1
    if (n < 1 || n > last) return null
    const date = month + '-' + String(n).padStart(2, '0')
    const state = example ? (i % 7 < 5 ? '上班' : '休息') : days ? (days[date] ?? '未知') : '未读取'
    return { date, n, state }
  })
}

export default function Feishu({ model }: { model: FeishuModel }) {
  const { connected, pending, check } = model
  const data = connected ? model.data : undefined
  const today = beijingDay()
  const current = today.slice(0, 7)
  const [month, pick] = useState(() => (data && validMonth(data.month) ? data.month : current))
  const calendarReady = data && data.month === month && !data.error && !pending
  const cells = monthCells(month, !connected, calendarReady ? data.days : undefined)
  const title = Number(month.slice(0, 4)) + ' 年 ' + Number(month.slice(5)) + ' 月'
  const select = (next: string) => {
    if (pending || month === next || !validMonth(next)) return
    pick(next)
    if (connected && data && !data.error) check(next)
  }
  const error = !pending && data?.error
  const info = !connected
    ? fileHelp
    : pending
      ? '正在通过本机服务只读检测，请稍候…'
      : error ||
        (calendarReady
          ? '排班来源 · ' + (data.calendar || '飞书排班日历') + '　未确认的日期标为未知。'
          : '点击「检测飞书连接」读取本人信息和所选月份的排班。')
  return (
    <div className="fs-panel" aria-busy={pending}>
      <div className="fs-summary">
        <Account key={data?.avatar} name={data?.name?.trim() || ''} avatar={data?.avatar || ''} />
        <div className="fs-cli">
          <small>飞书 CLI 版本</small>
          <strong>{data?.version || (pending ? '检测中…' : '未获取')}</strong>
        </div>
        <Status model={model} />
        <CheckButton model={model} month={month} />
      </div>
      <p role={error ? 'alert' : 'status'} className={'fs-info' + (error ? ' fs-warning' : '')}>
        {error ? <CircleAlert size={16} /> : <Info size={16} />}
        <span>{info}</span>
      </p>
      <div className="fs-calendar" role="group" aria-label="排班日历">
        <div className="fs-cal-head">
          <h3>
            <CalendarDays size={17} /> 排班日历{' '}
            {!connected && (
              <span className="fs-example" title="工作日与周末仅作示例，未读取飞书排班">
                示例排班
              </span>
            )}
          </h3>
          <div className="fs-nav">
            <button
              className="icon-btn"
              type="button"
              title="查看上个月的排班"
              aria-label="上个月"
              disabled={pending || month === '2000-01'}
              onClick={() => select(shiftMonth(month, -1))}
            >
              <ChevronLeft size={17} />
            </button>
            <b aria-live="polite" data-month={month}>
              {title}
            </b>
            <button
              className="icon-btn"
              type="button"
              title="查看下个月的排班"
              aria-label="下个月"
              disabled={pending || month === '2099-12'}
              onClick={() => select(shiftMonth(month, 1))}
            >
              <ChevronRight size={17} />
            </button>
            <button
              className="btn"
              type="button"
              title="返回北京时区的当前月份"
              disabled={pending || month === current}
              onClick={() => select(current)}
            >
              本月
            </button>
          </div>
        </div>
        <div className="fs-week" aria-hidden="true">
          {Array.from('一二三四五六日').map((d) => (
            <span key={d}>周{d}</span>
          ))}
        </div>
        <div className="fs-grid" aria-label={title + (connected ? '排班' : '示例排班')} role="list">
          {cells.map((d, i) =>
            d ? (
              <div
                role="listitem"
                key={d.date}
                className="fs-day"
                data-date={d.date}
                data-state={d.state}
                aria-current={d.date === today ? 'date' : undefined}
                title={(connected ? '' : '示例排班 · ') + d.date + ' · ' + d.state}
              >
                <b>{d.n}</b>
                <span>{d.state === '未读取' ? '—' : d.state}</span>
              </div>
            ) : (
              <div key={i} className="fs-spacer" aria-hidden="true" />
            ),
          )}
        </div>
        <div className="fs-foot">
          {!connected || calendarReady ? (
            (['上班', '休息', '未知'] as const).map((state) => (
              <span key={state} data-state={state}>
                {state} <b>{cells.filter((d) => d?.state === state).length}</b> 天
              </span>
            ))
          ) : (
            <span>{pending ? '正在读取排班…' : '未读取所选月排班'}</span>
          )}
          <small>{!connected ? '仅供预览，不代表实际排班' : '北京时间 · 只读'}</small>
        </div>
      </div>
    </div>
  )
}
