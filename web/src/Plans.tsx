import { useEffect, useRef, useState } from 'react'
import { useVirtualizer } from '@tanstack/react-virtual'
import {
  ArrowRight,
  Check,
  Clock3,
  History,
  PencilLine,
  Play,
  Search,
  Sparkles,
  Undo2,
  X,
} from 'lucide-react'
import './plans.css'

type Field = {
  id: number
  plan: number
  name: string
  wait: boolean
  current: number
  samples: number[]
  formula: number
  ai: number
  checked: boolean
  draft?: number
  source?: string
  version?: number
}
type Change = Pick<Field, 'id' | 'name' | 'wait' | 'current' | 'version'> & {
  value: number
  source: string
}
type Batch = { id: number; changes: Change[] }
type Panel = 'history' | 'preview' | 'undo' | 'detail' | 'edit' | 'analysis'
const tabs = ['已启用', '已停用', '高级任务']
const categories = ['全部结果', '已有建议', '样本不足', '已拟写']
const typeNames = ['全部字段', '仅执行时间', '仅等待时间']
const label = (n: number) => (n ? n + ' 分钟' : '无')
const kind = (f: { wait: boolean }) => (f.wait ? '最大等待' : '最大执行')
const group = (n: number) => (n < 155 ? 0 : n < 183 ? 1 : 2)
const stepNames = ['读取计划', '核对历史', '计算公式', 'AI 分析']
function seed(): Field[] {
  return Array.from({ length: 189 }, (_, plan) => {
    const channel = ['天猫', '京东', '拼多多', '抖音', '小红书', '淘宝', '快手'][plan % 7]
    const work = [
      '店铺经营日报',
      '推广费用汇总',
      '退货申请确认',
      '库存快照同步',
      '订单明细入库',
      '商品转化分析',
      '退款异常跟进',
      '广告效果追踪',
      '渠道销量汇总',
    ][plan % 9]
    const name = channel + ' · ' + work + ' / ' + ['旗舰店', '专营店', '直营店'][Math.floor(plan / 63)]
    return [true, false].map((wait, i) => {
      const id = plan * 2 + i,
        peak = wait ? 4 + (plan % 13) : 19 + (plan % 54)
      const samples = Array.from(
        { length: id % 13 === 7 ? 3 : 18 + (id % 12) },
        (_, j) => peak - ((j * 7 + id) % Math.ceil(peak / 2)),
      )
      const max = Math.max(...samples)
      const formula =
        samples.length < 5
          ? 0
          : wait
            ? Math.ceil((max + Math.max(0.3 * max, 10)) / 5) * 5
            : Math.ceil(max + Math.max(0.3 * max, 5))
      const current = wait ? (plan % 5 ? 10 : 0) : 20 + (plan % 6) * 5
      return {
        id,
        plan,
        name,
        wait,
        current,
        samples,
        formula,
        ai: formula && formula + (id % 4 === 1 ? 5 : 0),
        checked: group(plan) === 0 && formula > current,
      }
    })
  }).flat()
}
const adoptable = (f: Field) => f.draft === undefined && f.checked && f.ai > f.current
const changed = (f: Field) => f.draft !== undefined && f.current !== f.draft && f.checked

export default function Plans({ notify }: { notify: (s: string) => void }) {
  const [state] = useState<{ rows: Field[]; history: Batch[] }>(() => {
    try {
      const saved = sessionStorage.getItem('sentinel-demo:plans')
      if (saved) return JSON.parse(saved)
    } catch {}
    return { rows: seed(), history: [] }
  })
  const [rows, setRows] = useState(state.rows)
  const [tab, setTab] = useState(0),
    [type, setType] = useState(0),
    [cat, setCat] = useState(0)
  const [term, setTerm] = useState(''),
    [panel, show] = useState<Panel>()
  const [focus, setFocus] = useState(0),
    [input, setInput] = useState('')
  const [history, log] = useState(state.history),
    [batch, setBatch] = useState(0)
  const [rollback, setRollback] = useState<number[]>([])
  const [step, setStep] = useState(4),
    [running, run] = useState(false)
  const list = useRef<HTMLDivElement>(null),
    modal = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    try {
      sessionStorage.setItem('sentinel-demo:plans', JSON.stringify({ rows, history }))
    } catch {}
  }, [rows, history])
  const selection = rows.filter(
    (f) =>
      group(f.plan) === tab &&
      f.name.includes(term.trim()) &&
      (tab === 2
        ? f.wait
        : (!type || type === (f.wait ? 2 : 1)) &&
          (!cat || (cat === 3 ? f.draft !== undefined : cat === (f.formula ? 1 : 2)))),
  )
  const grouped = new Map<number, Field[]>()
  for (const f of selection) {
    if (!grouped.has(f.plan)) grouped.set(f.plan, [])
    grouped.get(f.plan)!.push(f)
  }
  const groups = Array.from(grouped.values())
  const advanced = tab === 2
  const selected = selection.filter((f) => f.checked)
  const pending = selection.filter(changed)
  const hidden = rows.filter(changed).length - pending.length
  const targets = selection.filter(adoptable)
  const field = rows[focus]
  const previous = history.find((h) => h.id === batch)?.changes ?? []
  const preview: Change[] =
    panel === 'undo' ? previous : pending.map((f) => ({ ...f, value: f.draft!, source: f.source! }))
  const virtual = useVirtualizer({
    count: groups.length,
    getScrollElement: () => list.current,
    overscan: 4,
    estimateSize: (i) => (advanced ? 52 : 48 + 48 * groups[i].length),
    getItemKey: (i) => groups[i][0].id,
  })
  useEffect(() => {
    list.current?.scrollTo(0, 0)
    virtual.measure()
  }, [type, cat, term, tab])
  useEffect(() => {
    if (panel) modal.current?.showModal()
    else modal.current?.close()
  }, [panel])
  useEffect(() => {
    if (!running) return
    const timer = window.setTimeout(() => {
      setStep(step + 1)
      if (step === 3) {
        run(false)
        notify('模拟分析完成，保留全部人工草稿')
      }
    }, 650)
    return () => clearTimeout(timer)
  }, [running, step])
  const patch = (fields: Field[], fn: (f: Field) => Partial<Field>) => {
    const keys = new Set(fields.map((f) => f.id))
    setRows((all) => all.map((f) => (keys.has(f.id) ? { ...f, ...fn(f) } : f)))
  }
  const adopt = (fields: Field[]) => {
    const eligible = fields.filter(adoptable)
    patch(eligible, (f) => ({ draft: f.ai, source: '采纳' }))
    notify('已采纳 ' + eligible.length + ' 项至草稿，可在预览前撤销')
  }
  const discard = (fields: Field[]) => patch(fields, () => ({ draft: undefined, source: undefined }))
  function commit() {
    if (panel === 'preview') {
      const id = history.length + 1
      log([{ id, changes: preview }, ...history])
      patch(pending, (f) => ({
        current: f.draft,
        version: id,
        draft: undefined,
        source: undefined,
        checked: false,
      }))
      notify('已模拟写入 ' + pending.length + ' 项，可在批次中撤回')
    } else {
      const restore = previous.filter((c) => rollback.includes(c.id) && rows[c.id].version === batch)
      patch(
        restore.map((c) => rows[c.id]),
        (f) => ({ current: restore.find((c) => c.id === f.id)!.current, version: 0, checked: false }),
      )
      notify('已模拟撤回 ' + restore.length + ' 项')
    }
    show(undefined)
  }
  const valid = (field.wait && input === '无') || (/^[1-9]\d*$/.test(input) && Number(input) <= 15840)
  const open = (f: Field, mode: Panel) => {
    setFocus(f.id)
    setInput(String(f.draft ?? f.formula ?? f.current).replace(/^0$/, f.wait ? '无' : ''))
    show(mode)
  }
  return (
    <div className="page pl">
      <div className="heading">
        <div>
          <h1>计划超时建议</h1>
          <p>共 189 个计划 · 等待与执行独立复核，全部操作仅在本页模拟</p>
        </div>
        <div className="actions">
          <button className="btn" title="按批次查看原值，可选择字段撤回" onClick={() => show('history')}>
            <History size={16} />
            写入批次
          </button>
          {!advanced && (
            <button
              className="btn primary"
              disabled={running || !pending.length}
              title="仅预览当前筛选中已勾选、有变动的草稿"
              onClick={() => show('preview')}
            >
              预览写入 ({pending.length})<ArrowRight size={15} />
            </button>
          )}
        </div>
      </div>
      {!advanced && (
        <div className="card pl-flow">
          {stepNames.map((name, i) => (
            <div key={name} className={step > i ? 'done' : step === i ? 'now' : ''}>
              <b>{step > i ? <Check size={15} /> : i + 1}</b>
              {name}
            </div>
          ))}
          <button
            className="btn"
            disabled={!selection.length}
            onClick={() => {
              if (step === 4) setStep(0)
              run(!running)
            }}
            title="对当前筛选范围回放四步模拟流程，保留现有结果"
          >
            <Play size={14} />
            {running ? '停止模拟' : step === 4 ? '模拟分析' : '继续模拟'} · {selection.length} 项
          </button>
        </div>
      )}
      <section className="card pl-panel">
        <div className="pl-tabs">
          {tabs.map((name, i) => (
            <button
              key={name}
              title={'仅显示' + name}
              disabled={running}
              aria-pressed={tab === i}
              onClick={() => {
                setTab(i)
                setTerm('')
                setCat(0)
                setType(0)
                setStep(4)
              }}
            >
              {name} <small>{[155, 28, 6][i]}</small>
            </button>
          ))}
        </div>
        <div className="pl-tools">
          <label>
            <Search size={16} />
            <input
              type="search"
              value={term}
              disabled={running}
              title="筛选本页全部计划，保留被隐藏的勾选"
              placeholder="搜索计划或应用"
              onChange={(e) => setTerm(e.target.value)}
            />
          </label>
          {advanced ? (
            <span>仅供查看</span>
          ) : (
            <>
              <select
                value={type}
                title="字段筛选限定分析、采纳与预览范围"
                disabled={running}
                onChange={(e) => setType(+e.target.value)}
              >
                {typeNames.map((n, i) => (
                  <option key={n} value={i}>
                    {n}
                  </option>
                ))}
              </select>
              <select
                value={cat}
                title="按建议状态过滤字段"
                disabled={running}
                onChange={(e) => setCat(+e.target.value)}
              >
                {categories.map((n, i) => (
                  <option key={n} value={i}>
                    {n}
                  </option>
                ))}
              </select>
              <button
                className="btn"
                disabled={running || !targets.length}
                title="仅采纳筛选内已勾选的上调项，保留手填"
                onClick={() => adopt(selection)}
              >
                采纳勾选 ({targets.length})
              </button>
            </>
          )}
        </div>
        {!advanced && (
          <div className="pl-scope">
            <label>
              <input
                type="checkbox"
                title="全选或取消本次筛选内的字段"
                checked={!!selected.length && selected.length === selection.length}
                ref={(el) => {
                  if (el) el.indeterminate = !!selected.length && selected.length < selection.length
                }}
                onChange={(e) => {
                  const checked = e.target.checked
                  patch(selection, () => ({ checked }))
                }}
              />{' '}
              已勾选 {selected.length} 项
            </label>
            <span>
              执行 {selected.filter((f) => !f.wait).length} · 等待 {selected.filter((f) => f.wait).length}
            </span>
            <span>仅采纳或手填后进入预览{hidden ? ' · 已排除隐藏草稿 ' + hidden + ' 项' : ''}</span>
          </div>
        )}
        <div className="pl-scroll">
          {!advanced && (
            <div className="pl-grid pl-head">
              {['计划 / 字段', '当前', '公式', 'AI 建议', '拟写值', '样本', '操作'].map((x) => (
                <span key={x}>{x}</span>
              ))}
            </div>
          )}
          <div ref={list} className="pl-list">
            {!groups.length ? (
              <div className="pl-empty">没有符合筛选条件的计划</div>
            ) : (
              <div style={{ height: virtual.getTotalSize(), position: 'relative' }}>
                {virtual.getVirtualItems().map((v) => {
                  const fields = groups[v.index],
                    hasDraft = fields.some((f) => f.source === '采纳')
                  return (
                    <div key={v.key} style={{ position: 'absolute', top: v.start, width: '100%' }}>
                      <div className="pl-plan">
                        <Clock3 size={16} />
                        <strong>{fields[0].name}</strong>
                        {advanced ? (
                          <span className="pill">只读</span>
                        ) : (
                          <>
                            {hasDraft && (
                              <button
                                title="仅撤销本计划当前显示的采纳，不影响手填"
                                onClick={() => discard(fields.filter((f) => f.source === '采纳'))}
                              >
                                <Undo2 size={14} />
                                撤销采纳
                              </button>
                            )}
                            <button
                              title="仅采纳本计划已勾选且符合筛选的上调建议"
                              disabled={running || !fields.some(adoptable)}
                              onClick={() => adopt(fields)}
                            >
                              <Sparkles size={14} />
                              一键采纳
                            </button>
                          </>
                        )}
                      </div>
                      {!advanced &&
                        fields.map((f) => (
                          <div className="pl-grid" key={f.id}>
                            <label>
                              <input
                                type="checkbox"
                                title="决定是否纳入采纳和预览"
                                checked={f.checked}
                                onChange={() => patch([f], () => ({ checked: !f.checked }))}
                              />
                              {kind(f)}
                            </label>
                            <span>{label(f.current)}</span>
                            <button title="查看公式使用的样本与最长耗时" onClick={() => open(f, 'detail')}>
                              {f.formula ? label(f.formula) : '样本不足'}
                            </button>
                            <button title="查看模拟建议理由" onClick={() => open(f, 'analysis')}>
                              {f.ai ? label(f.ai) : '—'}
                            </button>
                            <button title="直接编辑拟写时间" onClick={() => open(f, 'edit')}>
                              {f.draft !== undefined ? (
                                <>
                                  {label(f.draft)} <small>{f.source}</small>
                                </>
                              ) : (
                                '—'
                              )}
                            </button>
                            <button title="打开样本明细" onClick={() => open(f, 'detail')}>
                              {f.samples.length} 条
                            </button>
                            <span>
                              <button title="手填时长或撤销手填" onClick={() => open(f, 'edit')}>
                                <PencilLine size={14} />
                                编辑
                              </button>
                            </span>
                          </div>
                        ))}
                    </div>
                  )
                })}
              </div>
            )}
          </div>
        </div>
      </section>
      <dialog ref={modal} className="pl-dialog" aria-label="计划复核" onCancel={() => show(undefined)}>
        <button className="icon-btn" style={{ float: 'right' }} title="关闭" onClick={() => show(undefined)}>
          <X size={17} />
        </button>
        {(panel === 'detail' || panel === 'analysis') && (
          <>
            <h2>
              {panel === 'analysis' ? 'AI 复核' : '样本明细'} · {kind(field)}
            </h2>
            <p>
              {field.name} · 近 {field.formula ? 30 : 90} 天
            </p>
            {panel === 'detail' && (
              <>
                <div className="pl-samples">
                  {field.samples.map((n, i) => (
                    <span key={i}>{n} 分</span>
                  ))}
                </div>
                <p>
                  单次成功 {field.samples.length} 条，最长 {Math.max(...field.samples)} 分钟。
                </p>
              </>
            )}
            <p>
              公式 {field.formula ? label(field.formula) : '样本不足'}　·　AI 建议{' '}
              {field.ai ? label(field.ai) : '待核实'}
            </p>
            <b>AI 复核</b>
            <p>
              {!field.ai
                ? '样本不足 5 条，建议人工设定。'
                : field.ai === field.formula
                  ? '公式已覆盖样本峰值及余量，建议沿用。'
                  : '高峰时段处理量可能增长，建议在公式值上增加 5 分钟。'}
            </p>
            <div className="actions">
              {panel === 'analysis' && (
                <button className="btn" title="查看本字段依据" onClick={() => show('detail')}>
                  样本明细
                </button>
              )}
              <button className="btn" title="直接手动设置本字段" onClick={() => open(field, 'edit')}>
                编辑拟写值
              </button>
            </div>
          </>
        )}
        {panel === 'edit' && (
          <>
            <h2>编辑{kind(field)}时间</h2>
            <p>{field.name}</p>
            <input
              type="text"
              inputMode="numeric"
              value={input}
              title="1 到 15840 整分钟"
              onChange={(e) => setInput(e.target.value.trim())}
            />{' '}
            分钟
            {field.wait && (
              <button className="btn ghost" title="明确关闭等待上限" onClick={() => setInput('无')}>
                无（不限制等待）
              </button>
            )}
            <p>
              {valid
                ? '手填不改变勾选状态。已勾选且有变化的草稿才会进入预览。'
                : '请输入 1 至 15840 的整数。'}
            </p>
            <div className="actions">
              <button
                className="btn primary"
                disabled={!valid}
                title="保存至模拟草稿"
                onClick={() => {
                  patch([field], () => ({ draft: input === '无' ? 0 : +input, source: '手填' }))
                  show(undefined)
                }}
              >
                保存草稿
              </button>
              <button
                className="btn"
                title="清空本字段的拟写值"
                onClick={() => {
                  discard([field])
                  show(undefined)
                }}
              >
                清空草稿
              </button>
            </div>
          </>
        )}
        {panel === 'history' && (
          <>
            <h2>写入批次</h2>
            <p>{history.length ? '仅可撤回尚未被后续写入覆盖的字段。' : '暂无模拟写入记录'}</p>
            {history.map((h) => (
              <div key={h.id} className="pl-change">
                批次 #{h.id} · {h.changes.length} 项
                <button
                  className="btn"
                  title="选择本批可恢复的字段"
                  onClick={() => {
                    setRollback([])
                    setBatch(h.id)
                    show('undo')
                  }}
                >
                  查看与撤回
                </button>
              </div>
            ))}
          </>
        )}
        {(panel === 'preview' || panel === 'undo') && (
          <>
            <h2>{panel === 'undo' ? '撤回预览 · #' + batch : '写入预览'}</h2>
            <p>
              {panel === 'undo'
                ? '逐项勾选要恢复的字段，已撤回或有后续写入的项目不可选。'
                : '本次变更 ' + preview.length + ' 项，已排除 ' + hidden + ' 项隐藏草稿。'}{' '}
              仅影响模拟记录。
            </p>
            <div className="pl-diff">
              {preview.map((c) => (
                <label className="pl-change" key={c.id}>
                  {panel === 'undo' && (
                    <input
                      type="checkbox"
                      title="选择恢复字段"
                      disabled={rows[c.id].version !== batch}
                      checked={rollback.includes(c.id)}
                      onChange={(e) =>
                        setRollback(
                          e.target.checked ? [...rollback, c.id] : rollback.filter((id) => id !== c.id),
                        )
                      }
                    />
                  )}
                  <span>
                    {c.name}
                    <br />
                    <small>
                      {kind(c)} · {c.source}
                    </small>
                  </span>
                  <span>
                    {label(panel === 'undo' ? c.value : c.current)} →{' '}
                    <strong>{label(panel === 'undo' ? c.current : c.value)}</strong>
                  </span>
                </label>
              ))}
            </div>
            <div className="actions">
              <button title="关闭并继续编辑" className="btn" onClick={() => show(undefined)}>
                取消
              </button>
              <button
                className="btn primary"
                disabled={panel === 'undo' && !rollback.length}
                title="仅更新演示数据"
                onClick={commit}
              >
                {panel === 'undo' ? '确认模拟撤回' : '确认模拟写入'}
              </button>
            </div>
          </>
        )}
      </dialog>
    </div>
  )
}
