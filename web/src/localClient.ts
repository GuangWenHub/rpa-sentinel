import { useState } from 'react'
import type { FeishuModel } from './Feishu'

const loopback = location.protocol === 'http:' && location.hostname === '127.0.0.1'
const key = loopback ? location.hash.match(/^#sentinel=([\w-]{43})$/)?.[1] : undefined
if (key) history.replaceState(null, '', location.pathname)
export const localConnected = !!key
export const reopen = loopback && !key
const help = '本机助手连接已失效，请重新双击「启动本机预览.vbs」。'

export async function postLocal<T>(route: string, body: unknown): Promise<T> {
  if (!key || !['robots', 'watch', 'feishu', 'ping'].includes(route)) throw new Error(help)
  const abort = new AbortController()
  const timer = setTimeout(() => abort.abort(), 110000)
  try {
    const res = await fetch('/api/' + route, {
      method: 'POST',
      redirect: 'error',
      cache: 'no-store',
      credentials: 'omit',
      headers: { 'Content-Type': 'application/json', 'X-Sentinel': key },
      signal: abort.signal,
      body: JSON.stringify(body),
    })
    if (!res.ok) throw new Error()
    return await res.json()
  } catch {
    throw new Error(route === 'watch' ? '保存结果未确认，请重新打开本机预览并核对设置。' : help)
  } finally {
    clearTimeout(timer)
  }
}
if (key)
  window.setInterval(() => {
    postLocal('ping', {}).catch(() => {})
  }, 30000)

export function useFeishu(): FeishuModel {
  const [pending, busy] = useState(false)
  const [data, set] = useState<FeishuModel['data']>()
  return {
    pending,
    data,
    connected: localConnected,
    async check(month) {
      if (!key || pending) return
      busy(true)
      try {
        set(await postLocal<NonNullable<FeishuModel['data']>>('feishu', { month }))
      } catch {
        set({ month, days: {}, avatar: '', name: '', calendar: '', version: '', error: help })
      } finally {
        busy(false)
      }
    },
  }
}
