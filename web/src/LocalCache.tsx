import { useState } from 'react'
import { Database, Trash2 } from 'lucide-react'
import { postLocal } from './localClient'
import { discard } from './viewCache'
const choices = [
  ['pages', '页面快照', '运行看板、异常管理、执行记录和机器人列表的上次展示结果'],
  ['profile', '飞书资料', '本机保存的头像、姓名、CLI 版本和排班月历'],
  ['statistics', '运行统计', '图表快照、统计明细及旧版统计缓存，下次查询重新计算'],
] as const
export type CachePreview = {
  groups: Record<string, { count: number; version: string; statsVersion: string }>
}
export async function clearViews(preview: CachePreview) {
  const groups = Object.keys(preview.groups)
  const result = await postLocal<{ cleared: number }>('cache-clear', {
    confirm: true,
    groups,
    preview: preview.groups,
  })
  discard(groups)
  return result
}
export function LocalCache() {
  const [groups, pick] = useState<string[]>(['pages', 'statistics'])
  const [preview, set] = useState<CachePreview>()
  const [busy, wait] = useState(false)
  const [notice, say] = useState('')
  const count = Object.values(preview?.groups ?? {}).reduce((n, x) => n + x.count, 0)
  async function run() {
    wait(true)
    say('')
    try {
      if (preview) {
        const result = await clearViews(preview)
        say('已清除 ' + result.cleared + ' 份本机缓存。下次打开相关页面时将重新读取。')
        set(undefined)
      } else set(await postLocal<CachePreview>('cache-preview', { groups }))
    } catch (e) {
      set(undefined)
      say((e as Error).message)
    } finally {
      wait(false)
    }
  }
  return (
    <>
      <p>
        按类别清除本机所有连接的展示缓存。显示列、统计口径、巡检和机器人设置、提醒记录、历史证据、计划草稿和预约均保留。
      </p>
      {choices.map(([k, name, desc]) => (
        <label key={k} className="cfg-row cache-choice" title={'选择清除' + name}>
          <div>
            <h3>{name}</h3>
            <p>{desc}</p>
          </div>
          {preview?.groups[k] && <b>{preview.groups[k].count} 份</b>}
          <input
            type="checkbox"
            aria-label={name}
            disabled={busy}
            checked={groups.includes(k)}
            onChange={() => {
              set(undefined)
              say('')
              pick(groups.includes(k) ? groups.filter((x) => x !== k) : [...groups, k])
            }}
          />
        </label>
      ))}
      <div className="actions cache-buttons">
        {preview && (
          <button className="btn" disabled={busy} onClick={() => set(undefined)}>
            取消
          </button>
        )}
        <button
          className="btn"
          title="预览所选类别，再次确认才会清理"
          disabled={busy || !groups.length || (!!preview && !count)}
          onClick={run}
        >
          {preview ? <Trash2 size={16} /> : <Database size={16} />}
          {busy
            ? '正在处理…'
            : preview
              ? count
                ? '确认清除 ' + count + ' 份缓存'
                : '没有可清除的缓存'
              : '预览清除范围'}
        </button>
      </div>
      {notice && <p role="status">{notice}</p>}
    </>
  )
}
