// Browser memory is a paint cache only. The daemon owns all durable state.
import { useState, useSyncExternalStore } from 'react'
type Query = Record<string, unknown>
type Entry = { route: string; query: Query; value: unknown; at: number }
export type Bootstrap = { prefs: Query; views: Entry[]; epoch: number }
const cache = new Map<string, Entry>()
const prefs = new Map<string, unknown>()
const subscribers = new Set<() => void>()
let requests = 0
let persist: (key: string, value: unknown) => Promise<unknown>
let sequence = Promise.resolve()
const changed = () => subscribers.forEach((f) => f())
const subscribe = (f: () => void) => {
  subscribers.add(f)
  return () => {
    subscribers.delete(f)
  }
}
export function loading(delta: number) {
  requests += delta
  changed()
}
export function useLoading() {
  return useSyncExternalStore(subscribe, () => requests > 0)
}
function cacheKey(route: string, body: Query) {
  return route + '#' + JSON.stringify(body, Object.keys(body).sort())
}
export function peek<T>(route: string, body: Query): T | undefined {
  return cache.get(cacheKey(route, body))?.value as T | undefined
}
export function remember(route: string, body: Query, value: unknown, at = Date.now()) {
  const key = cacheKey(route, body)
  cache.delete(key)
  // Bound the hot set even for large reports, and never save search text.
  if (route === 'records' && (body.q || body.id)) return
  for (const [k, v] of cache) {
    if (v.route === route && (route !== 'records' || body.view === v.query.view)) cache.delete(k)
  }
  cache.set(key, { route, query: body, value, at })
}
export function hydrate(snapshot: Bootstrap | undefined, writer: typeof persist) {
  persist = writer
  prefs.clear()
  for (const [k, v] of Object.entries(snapshot?.prefs ?? {})) prefs.set(k, v)
  cache.clear()
  for (const e of snapshot?.views ?? []) remember(e.route, e.query, e.value, e.at)
}
export function discard(groups: string[]) {
  for (const [k, v] of cache) {
    if (groups.includes(v.route === 'feishu' ? 'profile' : v.route === 'stats' ? 'statistics' : 'pages'))
      cache.delete(k)
  }
  window.dispatchEvent(new CustomEvent('sentinel-cleared', { detail: groups }))
}
export function pref<T>(name: string, fallback: T): T {
  return prefs.has(name) ? (prefs.get(name) as T) : fallback
}
export function savePref(name: string, value: unknown) {
  prefs.set(name, value)
  sequence = sequence
    .then(async () => {
      await persist(name, value)
    })
    .catch(() => {
      window.dispatchEvent(new Event('sentinel-pref-failed'))
    })
}
export function usePreference<T>(name: string, fallback: T): [T, (value: T) => void] {
  const [value, set] = useState(() => pref<T>(name, fallback))
  return [
    value,
    (v: T) => {
      set(v)
      savePref(name, v)
    },
  ]
}
