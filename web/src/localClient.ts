import { loading, peek, remember } from './viewCache'
import { useState, useEffect } from 'react'
import type { FeishuModel } from './Feishu'

const loopback = location.protocol === 'http:' && location.hostname === '127.0.0.1'
const match = loopback
  ? location.hash.match(
      /^#sentinel=([\w-]{43})(?:&job=([\w-]{1,128})|&page=(plans|settings|stats|monitor|robots))?$/,
    )
  : null
const key = match?.[1]
export const focusPage = match?.[3]
export const focusJob = match?.[2]
if (key) history.replaceState(null, '', location.pathname)
export const localConnected = !!key
const help = '本机连接不可用，请从托盘或双击「启动新版巡检控制台.vbs」重新打开。'

let session: Promise<string> | undefined
async function exchange(ticket: string) {
  const res = await fetch('/api/session', {
    method: 'POST',
    redirect: 'error',
    cache: 'no-store',
    credentials: 'omit',
    headers: { 'Content-Type': 'application/json', 'X-Sentinel': ticket },
    body: '{}',
    signal: AbortSignal.timeout(7000),
  })
  if (!res.ok) throw new Error(help)
  const token = (await res.json()).key
  if (typeof token !== 'string' || !/^[-\w]{43}$/.test(token)) throw new Error(help)
  return token
}

export async function postLocal<T>(route: string, body: Record<string, unknown> = {}): Promise<T> {
  if (!key || !/^[a-z-]+$/.test(route)) throw new Error(help)
  const poll = route === 'robots' && body.poll === true
  const tracked = !poll && !['ui-pref', 'status', 'ping'].includes(route)
  if (tracked) loading(1)
  const abort = new AbortController()
  const timer = setTimeout(() => abort.abort(), route === 'status' || poll ? 8000 : 600000)
  try {
    const secret = await (session ??= exchange(key).catch((e) => {
      session = undefined
      throw e
    }))
    const res = await fetch('/api/' + route, {
      method: 'POST',
      redirect: 'error',
      cache: 'no-store',
      credentials: 'omit',
      headers: { 'Content-Type': 'application/json', 'X-Sentinel': secret },
      signal: abort.signal,
      body: JSON.stringify(body),
      keepalive: route === 'ui-pref' && JSON.stringify(body).length < 12000,
    })
    const data = await res.json()
    if (!res.ok)
      throw new Error(data?.error || (route === 'watch' ? '保存结果未确认，请重新打开并核对设置。' : help))
    return data as T
  } catch (error) {
    if (error instanceof TypeError || abort.signal.aborted)
      throw new Error('连接中断，操作结果待核实。请先刷新数据，避免重复操作。')
    throw error
  } finally {
    if (tracked) loading(-1)
    clearTimeout(timer)
  }
}

export function useFeishu(): FeishuModel & { restore: () => void } {
  const [pending, busy] = useState(false)
  const [data, set] = useState<FeishuModel['data']>()
  const [cached, mark] = useState(false)
  useEffect(() => {
    const clear = (e: Event) => {
      if ((e as CustomEvent<string[]>).detail.includes('profile')) {
        set(undefined)
        mark(false)
      }
    }
    window.addEventListener('sentinel-cleared', clear)
    return () => window.removeEventListener('sentinel-cleared', clear)
  }, [])
  return {
    pending,
    cached,
    restore() {
      set(peek('feishu', {}))
      mark(true)
    },
    data,
    connected: localConnected,
    async check(month) {
      if (!key || pending) return
      busy(true)
      try {
        const result = await postLocal<NonNullable<FeishuModel['data']>>('feishu', { month })
        if (result.name) remember('feishu', {}, result)
        set(result)
        mark(false)
      } catch {
        set({ month, days: {}, avatar: '', name: '', calendar: '', version: '', error: help })
      } finally {
        busy(false)
      }
    },
  }
}
