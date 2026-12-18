import { useEffect, useLayoutEffect, useState, useSyncExternalStore } from 'react'
import { AlertTriangle, Bell, Bot, Clock3, Hourglass, Moon, Sunset, Wifi, WifiOff } from 'lucide-react'
import { clock, day, read, remember, robots } from './data'
import {
  afterWork,
  createState,
  lastCheck,
  move,
  nextCheck,
  type Action,
  type Flag,
  type State,
} from './robotRules'
import './robots.css'

const key = 'robot-preview-v1'
const time = (t: number) => clock(t).slice(0, 5)
const stamp = (t: number) => day(t).slice(5).replace('-', '/') + ' ' + time(t)

// Keep one clock across route changes. Only the open robot panel subscribes to minute ticks.
function makeController() {
  const fresh = createState(robots, Date.now())
  const saved = read<State>(key, fresh)
  let state = { ...saved, list: fresh.list.map((r) => saved.list.find((item) => item.name === r.name) ?? r) }
  const listeners = new Set<() => void>()
  let timer = 0
  let connected = false
  let deliver = (_text: string) => {}
  function send(action: Action) {
    const { next, alerts } = move(state, action, Date.now(), connected)
    if (action.type !== 'tick' || next.checked !== state.checked) remember(key, next)
    state = next
    window.clearTimeout(timer)
    timer = window.setTimeout(() => send({ type: 'tick' }), 60_000 - (state.now % 60_000))
    listeners.forEach((refresh) => refresh())
    for (const event of alerts) deliver(event.message)
  }
  return {
    send,
    snapshot: () => state,
    subscribe(refresh: () => void) {
      listeners.add(refresh)
      return () => {
        listeners.delete(refresh)
      }
    },
    connect(available: boolean) {
      connected = available
      send({ type: 'resume' })
      const wake = () => {
        if (!document.hidden) send({ type: 'tick' })
      }
      document.addEventListener('visibilitychange', wake)
      return () => {
        window.clearTimeout(timer)
        document.removeEventListener('visibilitychange', wake)
      }
    },
    setAlert(handler: (text: string) => void) {
      deliver = handler
    },
  }
}

export function useRobots(available: boolean, alert: (s: string) => void) {
  const [controller] = useState(makeController)
  useLayoutEffect(() => controller.setAlert(alert), [controller, alert])
  useEffect(() => controller.connect(available), [controller, available])
  return { controller, available }
}

const flags: [Flag, string, string][] = [
  ['watch', '检测名单', '控制日常上下线提醒。取消后保留提醒偏好，不影响下班名单。'],
  ['down', '掉线提醒', '加入检测名单后，机器人从在线变为离线时提醒一次。'],
  ['up', '上线提醒', '加入检测名单后，机器人从离线变为在线时提醒一次。'],
  [
    'evening',
    '下班未上线提醒',
    '独立于检测名单。每天 17:00 至 18:00 每 10 分钟合并提醒，最后一次演示向本人加急。',
  ],
]

export default function Robots({ model }: { model: ReturnType<typeof useRobots> }) {
  const { controller, available } = model
  const { send } = controller
  const { now, list, log } = useSyncExternalStore(controller.subscribe, controller.snapshot)
  const online = list.filter((r) => r.online).length
  const watched = list.filter((r) => r.watch).length
  const evening = list.filter((r) => r.evening)
  const overdue = evening.filter((r) => !r.online)
  const check = nextCheck(now)
  const before = now < afterWork(now)
  return (
    <div className="page robots-page">
      <div className="heading">
        <div>
          <h1>机器人状态</h1>
          <p>
            共 {list.length} 台 · 日常检测 {watched} 台 · 勾选后在当前标签页生效
          </p>
        </div>
        <div className="actions robot-controls">
          <span title="独立演示时钟，前进时间只影响本页的模拟提醒">
            <Clock3 size={16} />
            演示时间 <b>{stamp(now)}</b>
          </span>
          <button
            className="btn"
            disabled={!before}
            title="快进到今天 17:00，立即核对下班名单"
            onClick={() => send({ type: 'evening' })}
          >
            <Sunset size={16} />
            跳到 17:00
          </button>
          <button
            className="btn"
            title="演示时间前进 10 分钟，核对新的提醒时段"
            onClick={() => send({ type: 'advance' })}
          >
            +10 分钟
          </button>
          <button
            className="btn"
            disabled={now >= lastCheck(now)}
            title="快进至今天最后一次检查，仍离线时演示向本人加急，不发送电话或短信"
            onClick={() => send({ type: 'final' })}
          >
            跳到 18:00
          </button>
          <button
            className="btn"
            title="跳至次日 00:00，下一轮下班提醒从 17:00 开始"
            onClick={() => send({ type: 'midnight' })}
          >
            <Moon size={15} />
            跳到次日
          </button>
        </div>
      </div>
      {!available && (
        <div role="status" className="robot-warning">
          <AlertTriangle size={18} />
          后端或影刀连接不可用，以下为上次记录。暂停发送提醒，恢复连接后继续检测。
        </div>
      )}
      <section className="card robot-panel" aria-label="机器人检测与提醒名单">
        <div className="robot-summary">
          <div className="actions">
            <h2>机器人名单</h2>
            {available ? (
              <>
                <span className="badge green">
                  <i />
                  在线 {online}
                </span>
                <span className={'badge ' + (online === list.length ? 'gray' : 'red')}>
                  <i />
                  离线 {list.length - online}
                </span>
              </>
            ) : (
              <span className="badge gray">
                <i />
                待核实 {list.length}
              </span>
            )}
          </div>
          <span>取消日常检测会保留上下线偏好，下班名单独立生效</span>
        </div>
        <div className="robot-columns robot-labels">
          <span>机器人</span>
          <span>连接状态</span>
          <span>最近变更</span>
          {flags.map(([flag, text, hint]) => (
            <span key={flag} title={hint}>
              {text}
            </span>
          ))}
          <span>演示操作</span>
        </div>
        {list.map((r) => (
          <div className="robot-columns robot-row" data-robot={r.name} key={r.name}>
            <strong>
              <Bot size={17} />
              {r.name}
            </strong>
            <span className={'badge ' + (!available ? 'gray' : r.online ? 'green' : 'red')}>
              <i />
              {!available && '上次'}
              {r.online ? '在线' : '离线'}
            </span>
            <time title={'上次状态变更于 ' + day(r.changed) + ' ' + clock(r.changed)}>
              {stamp(r.changed)}
            </time>
            {flags.map(([flag, text, hint]) => {
              const latent = !r.watch && (flag === 'up' || flag === 'down')
              const title = r.name + ' · ' + (latent ? '未加入检测名单，此选项暂不生效。' : '') + hint
              return (
                <label key={flag} title={title} className={latent ? 'robot-latent' : ''}>
                  <input
                    type="checkbox"
                    checked={r[flag]}
                    aria-label={r.name + ' ' + text}
                    title={title}
                    onChange={() => send({ type: 'setting', name: r.name, flag })}
                  />
                  <span>{text}</span>
                </label>
              )
            })}
            <button
              className="link"
              disabled={!available}
              title={
                available
                  ? '切换 ' + r.name + ' 的模拟连接状态，按当前勾选决定是否提醒'
                  : '连接恢复前无法模拟状态变化'
              }
              onClick={() => send({ type: 'flip', name: r.name })}
            >
              {r.online ? <WifiOff size={15} /> : <Wifi size={15} />}
              {r.online ? '模拟掉线' : '模拟上线'}
            </button>
          </div>
        ))}
      </section>
      <div className="robot-detail">
        <section className="card">
          <h2>
            <Hourglass size={17} />
            下班未上线提醒<span className="num">{evening.length} 台</span>
          </h2>
          <p>
            17:00 至 18:00 每 10 分钟检查一次，共 7 次。上线或取消勾选后停止。18:00
            仍离线时，向本人演示飞书电话 + 短信加急，未实际发送。
          </p>
          <div className="robot-check">
            <span>
              {!available
                ? '等待连接'
                : day(check) !== day(now)
                  ? '今日检查已结束'
                  : '下次检查 ' + time(check)}
            </span>
            <strong>
              {!available
                ? '待核实'
                : overdue.length
                  ? '离线 · ' + overdue.map((r) => r.name).join('、')
                  : evening.length
                    ? '名单内全部在线'
                    : '未选择机器人'}
            </strong>
          </div>
        </section>
        <section className="card">
          <h2>
            <Bell size={17} />
            提醒记录<small>在右上角铃铛开启系统通知</small>
          </h2>
          <div className="robot-log" aria-live="polite">
            {!log.length && <p>暂无提醒。可模拟掉线，或跳到 18:00 预览最后一次提醒。</p>}
            {log.map((e, i) => (
              <div key={i}>
                <time>{stamp(e.time)}</time>
                <span>{e.message}</span>
              </div>
            ))}
          </div>
        </section>
      </div>
    </div>
  )
}
