import { useCallback, useEffect, useRef, useState } from 'react'
import { Monitor, BellRing } from 'lucide-react'
import { problems, read, remember, type Run } from './data'

// These notifications come only from the offline fixture. A pending item
// has no accepted AI retry. Enabling a preference alone is not acceptance.
export const pendingAI = 'AI 自动重试 · 未发起'
export const errorBrief = (r: Run) => problems[r.problem][0] + ' · ' + problems[r.problem][1]

function permission() {
  try {
    return window.isSecureContext && 'Notification' in window ? Notification.permission : 'unsupported'
  } catch {
    return 'unsupported'
  }
}
const key = 'browser-notifications'
export function useSystemNotifications() {
  const [enabled, set] = useState(() => read(key, false) && permission() === 'granted')
  const active = useRef(enabled)
  const [status, report] = useState('')
  const [asking, wait] = useState(false)
  const live = useRef(new Map<string, Notification>())
  const toggle = useCallback((v: boolean) => {
    active.current = v
    set(v)
    remember(key, v)
    if (!v) {
      for (const item of live.current.values()) item.close()
      live.current.clear()
    }
  }, [])
  useEffect(() => {
    const refresh = () => {
      if (active.current && permission() !== 'granted') {
        toggle(false)
        report('通知权限不可用，仍保留页面提醒。')
      }
    }
    window.addEventListener('focus', refresh)
    return () => window.removeEventListener('focus', refresh)
  }, [toggle])
  const send = useCallback(
    (title: string, body: string, tag: string) => {
      if (!active.current) return
      if (permission() !== 'granted') {
        toggle(false)
        report('通知权限不可用，仍保留页面提醒。')
        return
      }
      try {
        const n = new Notification(title, { body: body + '（模拟）', tag: 'sentinel-' + tag, lang: 'zh-CN' })
        live.current.set(tag, n)
        n.onclick = () => {
          window.focus()
          n.close()
        }
        n.onclose = () => {
          if (live.current.get(tag) === n) live.current.delete(tag)
        }
        n.onerror = () => {
          if (live.current.get(tag) === n) live.current.delete(tag)
          report('系统未接收通知，请检查浏览器和系统通知设置。')
        }
        report('已请求系统显示通知。实际弹出受浏览器和系统设置影响。')
      } catch {
        report('当前环境无法发送系统通知，仍保留页面提醒。')
      }
    },
    [toggle],
  )
  async function change() {
    if (enabled) {
      toggle(false)
      report('此标签页的系统通知已关闭。')
      return
    }
    wait(true)
    try {
      if (permission() === 'default') await Notification.requestPermission()
      const ok = permission() === 'granted'
      toggle(ok)
      report(ok ? '系统通知已开启。' : '未获得通知权限，仍保留页面提醒。')
    } catch {
      report('无法申请通知权限，请检查浏览器站点设置。')
    } finally {
      wait(false)
    }
  }
  const scan = useCallback(
    (fresh: Run[]) => {
      if (!fresh.length) return
      const r = fresh[0]
      send(r.name, errorBrief(r) + '\n' + pendingAI, 'failure')
    },
    [send],
  )
  const robot = useCallback((message: string) => send('机器人状态提醒', message, 'robot'), [send])
  return {
    enabled,
    asking,
    change,
    status,
    scan,
    robot,
    test: () =>
      send('每日_天猫超市_销售数据记录', '页面元素定位超时 · 未找到「导出明细」按钮。\n' + pendingAI, 'test'),
  }
}
export function SystemNotifications({ system }: { system: ReturnType<typeof useSystemNotifications> }) {
  const access = permission()
  const blocked = access === 'denied' || access === 'unsupported'
  return (
    <section className="os-alerts" aria-label="系统通知">
      <div className="splitline">
        <strong>
          <Monitor size={16} />
          系统通知
        </strong>
        <div className="actions">
          {system.enabled && (
            <button className="link" title="向本机系统发送一条含模拟任务名和原因的通知" onClick={system.test}>
              <BellRing size={14} />
              发送测试通知
            </button>
          )}
          <button
            className="btn"
            title="仅向当前操作系统发送模拟提醒，无外部消息"
            disabled={system.asking || (blocked && !system.enabled)}
            onClick={system.change}
          >
            {system.enabled ? '关闭系统通知' : '开启系统通知'}
          </button>
        </div>
      </div>
      <small role="status">
        {access === 'unsupported'
          ? '当前浏览器或本地文件环境不支持系统通知。'
          : access === 'denied'
            ? '浏览器已阻止通知，请先在站点权限中允许。'
            : system.status || '开启后，巡检异常和机器人提醒也会发到本机通知中心。'}
      </small>
      <small>仅在本标签页打开期间生效。关闭页面后由运行中的 Windows 哨兵负责真实巡检提醒。</small>
    </section>
  )
}
