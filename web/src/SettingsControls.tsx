import { useRef, useState, type ReactNode } from 'react'
import { Puzzle, FileJson, Download, Plus, Search, X } from 'lucide-react'
import { downloadPlugin, pluginName, pluginVersion } from './plugin'

export function Switch({
  label,
  hint,
  value,
  change,
  children,
}: {
  children?: ReactNode
  label: string
  hint: string
  value: boolean
  change: (v: boolean) => void
}) {
  return (
    <div className="cfg-row">
      <div>
        <h3>{label}</h3>
        <p>{hint}</p>
        {children}
      </div>
      <button
        type="button"
        className="cfg-switch"
        role="switch"
        aria-label={label}
        aria-checked={value}
        title={hint}
        onClick={() => change(!value)}
      >
        <span />
      </button>
    </div>
  )
}

type VersionResult = {
  text: string
  state?: 'error' | 'match' | 'old' | 'new'
}

function versionParts(value: string) {
  const parts = value.split('.')
  if (parts.length > 4 || parts.some((v) => !/^(0|[1-9]\d{0,4})$/.test(v) || Number(v) > 65535)) return
  const values = parts.map(Number)
  return values.some((n) => n > 0) ? values : undefined
}

function compareVersion(value: unknown, source: '手动输入' | '所选文件' | '已连接插件'): VersionResult {
  const local = typeof value === 'string' && versionParts(value)
  const bundled = versionParts(pluginVersion)
  if (!bundled) return { state: 'error', text: '随附版本格式无效，无法比较。' }
  if (!local)
    return { state: 'error', text: '版本格式无效，请使用 1 至 4 段数字，如 ' + pluginVersion + '。' }
  const prefix = source + ' v' + value + ' · '
  for (let i = 0; i < Math.max(local.length, bundled.length); i++) {
    const delta = (local[i] ?? 0) - (bundled[i] ?? 0)
    if (delta < 0) return { state: 'old', text: prefix + '低于随附版本，可下载更新。' }
    if (delta > 0) return { state: 'new', text: prefix + '高于随附版本，建议保留。' }
  }
  return { state: 'match', text: prefix + '与随附版本一致。' }
}

export function PluginTools({ detect }: { detect?: () => Promise<{ version: string; patrol: boolean }> }) {
  const [pending, wait] = useState(false)
  const [version, setVersion] = useState('')
  const [connected, setConnected] = useState('')
  const [result, setResult] = useState<VersionResult>({ text: '未检查' })
  const [downloadError, setDownloadError] = useState(false)
  const picker = useRef<HTMLInputElement>(null)
  const sequence = useRef(0)
  async function probe() {
    if (!detect || pending) return
    wait(true)
    setConnected('')
    setResult({ text: '正在等待已配对插件响应…' })
    try {
      const { version, patrol } = await detect()
      const comparison = compareVersion(version, '已连接插件')
      if (comparison.state !== 'error') setConnected(version)
      setResult({
        ...comparison,
        text: comparison.text + (patrol ? ' 已允许读取巡检历史。' : ' 请在插件中勾选「允许读取巡检历史」。'),
      })
    } catch (error) {
      setResult({
        state: 'error',
        text: error instanceof Error ? error.message : '未连接插件，请核对自动连接开关。',
      })
    } finally {
      wait(false)
    }
  }
  const check = () => {
    sequence.current++
    setResult(compareVersion(version.trim().replace(/^v/i, ''), '手动输入'))
  }
  async function inspect(file: File) {
    const request = ++sequence.current
    setVersion('')
    if (file.name.toLowerCase() !== 'manifest.json' || file.size > 1024 * 1024) {
      setResult({ text: '请选择小于等于 1 MB 的 manifest.json 文件。', state: 'error' })
      return
    }
    setResult({ text: '正在读取所选文件…' })
    try {
      const manifest = JSON.parse(await file.text())
      if (request !== sequence.current) return
      if (!manifest || typeof manifest !== 'object' || Array.isArray(manifest)) {
        setResult({ text: '插件清单格式无效，请重新选择 manifest.json。', state: 'error' })
      } else if (manifest.name !== pluginName) {
        setResult({ text: '插件名称不匹配，请选择「' + pluginName + '」的 manifest.json。', state: 'error' })
      } else setResult(compareVersion(manifest.version, '所选文件'))
    } catch {
      if (request === sequence.current)
        setResult({ text: '无法读取插件清单，请检查 JSON 格式。', state: 'error' })
    }
  }
  return (
    <section className="cfg-plugin" aria-label="配套浏览器插件">
      <div className="cfg-plugin-heading">
        <h3>
          <Puzzle size={17} />
          {pluginName}
          <small>
            {!detect
              ? '随附版本 v' + pluginVersion
              : pending
                ? '正在检测…'
                : connected
                  ? '已连接 v' + connected
                  : result.state === 'error'
                    ? '未能确认版本'
                    : '尚未检测'}
          </small>
        </h3>
        <button
          type="button"
          className="btn"
          title="下载随附的插件 ZIP，需自行解压并在浏览器中加载"
          onClick={() => {
            setDownloadError(false)
            try {
              downloadPlugin()
            } catch {
              setDownloadError(true)
            }
          }}
        >
          <Download size={16} />
          下载配套插件{detect ? ' v' + pluginVersion : ''}
        </button>
      </div>
      {downloadError && (
        <p className="cfg-plugin-fail" role="alert">
          无法发起下载，请检查浏览器的本地下载权限。
        </p>
      )}
      {detect ? (
        <>
          <p>检测已配对且开启自动连接的插件，只核对版本和巡检开关。无需读取影刀业务数据。</p>
          <button
            type="button"
            className="btn"
            title="向配套插件发送本机签名验证，约需 10 秒"
            disabled={pending}
            onClick={probe}
          >
            <Puzzle size={15} />
            {pending ? '检测中…' : '检测已连接插件'}
          </button>
        </>
      ) : (
        <>
          <p>请选择插件目录中的 manifest.json，或输入版本号。仅在本页比较，不上传、不保存。</p>
          <div className="cfg-tools">
            <input
              type="file"
              ref={picker}
              hidden
              accept=".json,application/json"
              aria-label="本地插件清单"
              title="选择配套插件的 manifest.json，读取名称和版本"
              onChange={(e) => {
                const file = e.currentTarget.files?.[0]
                e.currentTarget.value = ''
                if (file) void inspect(file)
              }}
            />
            <button
              type="button"
              className="btn"
              title="选择插件清单，自动核对名称和版本号"
              onClick={() => picker.current?.click()}
            >
              <FileJson size={15} />
              选择 manifest.json
            </button>
            <span>或</span>
            <input
              type="text"
              autoComplete="off"
              spellCheck={false}
              aria-label="本地插件版本"
              title="填写配套插件页面显示的版本号，回车检查"
              placeholder={'本地版本，如 ' + pluginVersion}
              value={version}
              onChange={(e) => {
                sequence.current++
                setVersion(e.target.value)
                setResult({ text: '未检查' })
              }}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.nativeEvent.isComposing) check()
              }}
            />
            <button
              className="btn"
              type="button"
              title="将手动输入的版本号与随附版本逐段比较"
              onClick={check}
            >
              检查版本
            </button>
          </div>
        </>
      )}
      <p role="status" className="cfg-plugin-result" data-state={result.state}>
        {result.text}
      </p>
      <p>
        解压 ZIP 后，在浏览器的扩展管理页开启开发者模式，加载含 manifest.json
        的文件夹。自动连接还需将本机当前用户配对生成的 desktop.pub 放到与 manifest.json
        同一目录，再重新加载插件。下载包不含配对文件。
      </p>
    </section>
  )
}

export function Keywords({
  defaultWords,
  words,
  update,
}: {
  defaultWords: string[]
  words: string[]
  update: (next: string[]) => void
}) {
  const [input, type] = useState('')
  const terms = [
    ...new Set(
      input
        .split(/[\n,，、;；]+/)
        .map((x) => x.trim())
        .filter(Boolean),
    ),
  ].filter((x) => !words.includes(x))
  const append = () => {
    if (!terms.length) return
    update([...words, ...terms])
    type('')
  }
  return (
    <div className="cfg-keywords">
      <div className="cfg-tools">
        <input
          placeholder="输入关键词，用逗号分隔"
          aria-label="风险关键词"
          title="回车添加，可一次输入多个关键词"
          value={input}
          maxLength={300}
          onChange={(e) => type(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.nativeEvent.isComposing) append()
          }}
        />
        <button
          type="button"
          className="btn"
          title="加入新关键词，自动勾选任务名称中包含它的任务"
          disabled={!terms.length}
          onClick={append}
        >
          <Plus size={15} />
          添加关键词
        </button>
        <button
          type="button"
          className="btn"
          title="补回缺失的默认关键词，保留自定义词"
          disabled={defaultWords.every((x) => words.includes(x))}
          onClick={() => update([...new Set([...defaultWords, ...words])])}
        >
          补回默认词
        </button>
      </div>
      <div className="cfg-tags">
        {words.map((word) => (
          <button
            type="button"
            key={word}
            aria-label={'移除关键词 ' + word}
            title={'移除「' + word + '」并更新自动勾选，保留手选任务'}
            onClick={() => update(words.filter((w) => w !== word))}
          >
            {word}
            <X size={13} />
          </button>
        ))}
        {!words.length && <small>未设关键词，仍按手动勾选名单保护。</small>}
      </div>
    </div>
  )
}

export function Names({
  tasks,
  fixedLoops,
  names,
  update,
  loop,
  keywords = [],
}: {
  tasks: string[]
  fixedLoops?: string[]
  names: string[]
  update: (list: string[]) => void
  loop: boolean
  keywords?: string[]
}) {
  const automatic = (name: string) => (fixedLoops ? fixedLoops.includes(name) : /^(10|20)min_/.test(name))
  const [query, search] = useState('')
  const [only, setOnly] = useState(false)
  const match = query.trim().toLowerCase()
  // Keep initially selected tasks near the top without moving a row after each click.
  const [pinned] = useState(() => names.filter((name) => !loop || !automatic(name)))
  const list = [
    ...new Set([...pinned.filter((n) => names.includes(n) || tasks.includes(n)), ...tasks, ...names]),
  ].map((name) => {
    const hits = keywords.filter((k) => name.includes(k))
    const manual = names.includes(name)
    const checked = manual || hits.length > 0 || !!fixedLoops?.includes(name)
    const prefix = loop && automatic(name)
    return { name, hits, manual, checked, prefix }
  })
  const items = list
    .filter((row) => row.name.toLowerCase().includes(match) && (!only || row.checked))
    .sort((a, b) =>
      loop ? Number(b.prefix) - Number(a.prefix) : Number(!!b.hits.length) - Number(!!a.hits.length),
    )
  const choices = items
    .filter((row) => !row.hits.length && !(fixedLoops && row.prefix))
    .map((row) => row.name)
  const all = !!choices.length && choices.every((x) => names.includes(x))
  const addCustom = !!match && !list.some((row) => row.name.toLowerCase() === match)
  return (
    <section>
      <div className="cfg-row">
        <div>
          <h3>
            {loop ? '循环任务名单' : '自动重试黑名单'} · {list.filter((row) => row.checked).length}
          </h3>
          <p>
            {loop
              ? fixedLoops
                ? '前缀识别为内置规则，自动勾选。其余任务按完整名称匹配。'
                : '10min_ 和 20min_ 开头的任务默认勾选，可逐项取消。其他任务按完整名称匹配。'
              : '命中关键词的任务自动勾选。移除对应关键词后，手选任务仍受保护。手动重试需要确认。'}
          </p>
        </div>
      </div>
      <div className="cfg-tools">
        <label>
          <Search size={16} />
          <input
            title="按任务名搜索，保留其他勾选。也可输入完整名称添加任务"
            type="search"
            placeholder="搜索或输入完整任务名"
            value={query}
            maxLength={180}
            onChange={(e) => search(e.target.value)}
          />
        </label>
        <button
          type="button"
          className="btn"
          aria-pressed={only}
          title="查看所有勾选项，包括自动匹配的任务"
          onClick={() => setOnly(!only)}
        >
          {only ? '显示全部' : '只看已选'}
        </button>
        <button
          type="button"
          className="btn"
          disabled={!choices.length}
          title="仅改变当前可见的可编辑勾选项，保留隐藏项及关键词保护"
          onClick={() => {
            update(all ? names.filter((n) => !choices.includes(n)) : [...new Set([...names, ...choices])])
          }}
        >
          {all ? '取消当前勾选' : '勾选搜索结果'}
        </button>
      </div>
      <div className="cfg-names">
        {items.map(({ name, hits, checked, prefix, manual }) => {
          const byKeyword = hits.length > 0
          const reason = byKeyword
            ? (manual ? '手选 · ' : '') + '关键词「' + hits.join('、') + '」'
            : prefix
              ? checked
                ? '前缀识别'
                : '已取消识别'
              : manual
                ? '手动选择'
                : ''
          const fixed = !!fixedLoops && prefix
          const hint = fixed
            ? '由内置循环规则识别'
            : byKeyword
              ? '由关键词保护，移除相应关键词后可取消'
              : checked
                ? '取消勾选此任务'
                : '勾选此任务'
          return (
            <label key={name} title={hint}>
              <input
                type="checkbox"
                title={hint}
                aria-label={name}
                disabled={fixed || byKeyword}
                checked={checked}
                onChange={(e) =>
                  update(e.target.checked ? [...names, name] : names.filter((x) => x !== name))
                }
              />
              <span>{name}</span>
              {reason && (
                <small className={byKeyword || (prefix && checked) ? 'cfg-auto' : ''}>{reason}</small>
              )}
            </label>
          )
        })}
        {!items.length && !addCustom && <p>未找到匹配任务</p>}
        {addCustom && (
          <button
            type="button"
            className="cfg-custom"
            title="把输入内容作为完整任务名加入名单"
            onClick={() => update([...names, query.trim()])}
          >
            <Plus size={15} />
            按完整名称添加「{query.trim()}」
          </button>
        )}
      </div>
    </section>
  )
}
