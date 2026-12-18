import { useEffect, useRef, useState, type ReactNode } from 'react'
import {
  AlarmClock,
  AlertTriangle,
  BadgeCheck,
  Bot,
  Check,
  ChevronRight,
  CalendarDays,
  ListChecks,
  Cable,
  Puzzle,
  FileJson,
  Download,
  Plus,
  X,
  RotateCcw,
  Search,
  ShieldCheck,
} from 'lucide-react'
import { downloadPlugin, pluginName, pluginVersion } from './plugin'
import { tasks, pageNames, defaults, read, remember, restoreConfig, type Config } from './data'
import './settings.css'
import Feishu, { FeishuQuick, type FeishuModel } from './Feishu'

const tabs = ['巡检计划', '循环任务', 'AI 分析', '重试保护', '影刀连接', '飞书连接']
const icons = [AlarmClock, ListChecks, Bot, ShieldCheck, Cable, CalendarDays]
const automatic = (name: string) => /^(10|20)min_/.test(name)
const validInt = (n: number, max: number) => Number.isInteger(n) && n >= 1 && n <= max

function Switch({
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

const connections: [Config['connection'], string, string][] = [
  ['plugin', '插件实时连接', '通过配套浏览器插件获取控制台记录'],
  ['key', '仅使用影刀 API Key', '使用影刀公有云 OpenAPI'],
  ['fallback', '插件优先，API Key 备用', '插件断开时用 Key 继续基础巡检'],
]
const endpointError = '请检查 AI 的 Base URL。使用 HTTPS 或本机 HTTP，地址中请勿包含账号、密钥或查询参数。'
function validUrl(value: string) {
  const input = value.trim()
  if (!/^https?:\/\//i.test(input) || /[\s@?#%\\]|(?:sk-|token|api[_-]?key|secret|password)/i.test(input))
    return false
  try {
    const url = new URL(input)
    return (
      !url.username &&
      !url.password &&
      !url.search &&
      !url.hash &&
      (url.protocol === 'https:' || ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname))
    )
  } catch {
    return false
  }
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

function compareVersion(value: unknown, source: '手动输入' | '所选文件'): VersionResult {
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

function PluginTools() {
  const [version, setVersion] = useState('')
  const [result, setResult] = useState<VersionResult>({ text: '未检查' })
  const [downloadError, setDownloadError] = useState(false)
  const picker = useRef<HTMLInputElement>(null)
  const sequence = useRef(0)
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
          <small>随附版本 v{pluginVersion}</small>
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
          下载配套插件
        </button>
      </div>
      {downloadError && (
        <p className="cfg-plugin-fail" role="alert">
          无法发起下载，请检查浏览器的本地下载权限。
        </p>
      )}
      <p>
        离线页面无法读取浏览器已安装的版本。请选取插件目录中的清单，或输入版本号。仅在本页比较，不上传、不保存。
      </p>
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
        <button className="btn" type="button" title="将手动输入的版本号与随附版本逐段比较" onClick={check}>
          检查版本
        </button>
      </div>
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

function Credentials({
  mode,
  invalid,
  model,
}: {
  mode: 'ai' | Config['connection']
  invalid?: string
  model?: string
}) {
  const [id, setId] = useState('')
  const [secret, setSecret] = useState('')
  const [result, show] = useState<'ready' | 'passed' | 'invalid'>('ready')
  useEffect(() => show('ready'), [model])
  const ai = mode === 'ai'
  const needsKey = mode !== 'plugin'
  const issue = invalid || (needsKey && (!secret.trim() || (!ai && !id.trim())) ? '请先填入演示凭据。' : '')
  const label = ai ? 'API Key' : 'Access Key Secret'
  const hint = '只能使用虚构值。保存设置、切换分组或离开后清空，不写入浏览器存储。'
  return (
    <div className="cfg-test">
      {needsKey && (
        <>
          <p className="cfg-privacy">
            <ShieldCheck size={16} />
            请勿输入真实凭据。仅供离线演示，保存时清空。
          </p>
          <div className="cfg-keys">
            {!ai && (
              <label>
                Access Key ID
                <input
                  type="password"
                  autoComplete="new-password"
                  aria-label="Access Key ID"
                  title={hint}
                  placeholder="演示 Access Key ID"
                  value={id}
                  onChange={(e) => {
                    setId(e.target.value)
                    show('ready')
                  }}
                />
              </label>
            )}
            <label>
              {label}
              <input
                type="password"
                autoComplete="new-password"
                title={hint}
                aria-label={label}
                placeholder={'演示 ' + label}
                value={secret}
                onChange={(e) => {
                  setSecret(e.target.value)
                  show('ready')
                }}
              />
            </label>
          </div>
        </>
      )}
      <div className="cfg-tools">
        {needsKey && (
          <button
            className="btn"
            type="button"
            title="用虚构字符串填充本页密钥框，替换现有输入"
            onClick={() => {
              if (!ai) setId('demo-id')
              setSecret('demo-only')
              show('ready')
            }}
          >
            填入演示凭据
          </button>
        )}
        <button
          className="btn"
          type="button"
          title="仅在本机检查演示输入，不联网，也不验证真实授权"
          onClick={() => show(issue ? 'invalid' : 'passed')}
        >
          <Cable size={15} />
          测试连接
        </button>
        <span
          role="status"
          className={result === 'ready' ? '' : result === 'invalid' ? 'cfg-invalid' : 'cfg-pass'}
        >
          {result === 'ready'
            ? '仅模拟，不发起网络请求'
            : result === 'invalid'
              ? issue
              : '离线模拟通过，未连接真实服务'}
        </span>
      </div>
    </div>
  )
}

function Keywords({ words, update }: { words: string[]; update: (next: string[]) => void }) {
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
          disabled={defaults.keywords.every((x) => words.includes(x))}
          onClick={() => update([...new Set([...defaults.keywords, ...words])])}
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

function Names({
  names,
  update,
  loop,
  keywords = [],
}: {
  names: string[]
  update: (list: string[]) => void
  loop: boolean
  keywords?: string[]
}) {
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
    const checked = manual || hits.length > 0
    const prefix = loop && automatic(name)
    return { name, hits, manual, checked, prefix }
  })
  const items = list
    .filter((row) => row.name.toLowerCase().includes(match) && (!only || row.checked))
    .sort((a, b) =>
      loop ? Number(b.prefix) - Number(a.prefix) : Number(!!b.hits.length) - Number(!!a.hits.length),
    )
  const choices = items.filter((row) => !row.hits.length).map((row) => row.name)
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
              ? '10min_ 和 20min_ 开头的任务默认勾选，可逐项取消。其他任务按完整名称匹配。'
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
          const hint = byKeyword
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
                disabled={byKeyword}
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

export default function Settings({
  config,
  save,
  notify,
  initialTab,
  feishu,
}: {
  feishu: FeishuModel
  config: Config
  save: (v: Config) => boolean
  notify: (s: string) => void
  initialTab?: string
}) {
  const [tab, go] = useState(() => Math.max(0, tabs.indexOf(initialTab ?? '')))
  const [revision, clearKeys] = useState(0)
  const [draft, set] = useState(() =>
    restoreConfig(read<Partial<Config> | null>('configDraft', null) ?? config),
  )
  const values = { ...draft, paused: config.paused }
  const dirty = JSON.stringify(values) !== JSON.stringify(config)
  const pending = useRef(false)
  const message = useRef(notify)
  message.current = notify
  const api = values.backend === 'OpenAI 兼容 API'
  const aiError =
    api && !validUrl(values.apiUrl)
      ? endpointError
      : !(api ? values.apiModel : values.model).trim()
        ? '请填写 AI 分析的模型名称。'
        : ''
  const error =
    !values.start || !values.end || values.start >= values.end
      ? '结束时间必须晚于开始时间，不支持跨日。'
      : !validInt(values.frequency, 1440)
        ? '巡检频率需为 1 至 1440 的整数。'
        : !validInt(values.threshold, 1000)
          ? '连续异常次数需为 1 至 1000 的整数。'
          : aiError
  const change = (diff: Partial<Config>) => {
    const next = { ...values, ...diff }
    const unsaved = JSON.stringify(next) !== JSON.stringify(config)
    set(next)
    pending.current = unsaved
    // Never persist a partially typed URL: a userinfo prefix may look like a hostname before @.
    remember('configDraft', unsaved ? { ...next, apiUrl: config.apiUrl } : null)
  }
  useEffect(() => {
    pending.current = dirty
    return () => {
      if (pending.current) message.current('已保留未保存的设置草稿，地址和密钥除外')
    }
  }, [])
  function submit() {
    if (error || !dirty) return
    const next = {
      ...values,
      model: values.model.trim(),
      apiUrl: validUrl(values.apiUrl) ? values.apiUrl.trim() : config.apiUrl,
      apiModel: values.apiModel.trim(),
    }
    const saved = save(next)
    set(next)
    clearKeys((v) => v + 1)
    remember('configDraft', null)
    pending.current = false
    notify(saved ? '已保存本次演示设置，未保存密钥' : '浏览器未允许保存启动页，当前仅在此标签页生效')
  }
  return (
    <div className="page cfg">
      <div className="heading">
        <div>
          <h1>巡检设置</h1>
          <p>可记住下次打开的页面，其他演示设置仅在当前标签页生效。</p>
        </div>
        <div className="actions">
          <span role="status" className={dirty ? 'cfg-dirty' : 'cfg-saved'}>
            {dirty ? <AlertTriangle size={15} /> : <BadgeCheck size={16} />}
            {dirty ? '有未保存修改' : '已保存'}
          </span>
          <button
            type="button"
            disabled={!dirty}
            className="btn"
            title="还原到上次保存的全部设置"
            onClick={() => {
              change(config)
              clearKeys((v) => v + 1)
            }}
          >
            <RotateCcw size={15} />
            还原
          </button>
          <button
            type="button"
            className="btn primary"
            disabled={!dirty || !!error}
            title={error || '应用所有设置分组的修改'}
            onClick={submit}
          >
            <Check size={16} />
            保存设置
          </button>
        </div>
      </div>
      {error && (
        <div className="cfg-error" role="alert">
          <AlertTriangle size={16} />
          {error}
        </div>
      )}
      <div className="cfg-layout">
        <div className="cfg-side card">
          {tabs.map((name, i) => {
            const Icon = icons[i]
            return (
              <button
                type="button"
                key={name}
                onClick={() => go(i)}
                aria-pressed={i === tab}
                title={'编辑' + name}
              >
                <Icon size={17} />
                {name}
                <ChevronRight size={14} />
              </button>
            )
          })}
          <div className="cfg-summary">
            <small>已保存的巡检安排</small>
            <b>
              {config.start} – {config.end}
            </b>
            <p>
              {config.paused ? '已暂停' : config.roster ? '按排班执行' : '每天执行'} · 每 {config.frequency}{' '}
              分钟
            </p>
          </div>
        </div>
        <section className="cfg-panel card" key={tab}>
          <h2>{tabs[tab]}</h2>
          {!tab && (
            <>
              <div className="cfg-row">
                <div>
                  <h3>启动页面</h3>
                  <p>保存后，下次打开预览时直接进入所选页面。</p>
                </div>
                <select
                  aria-label="启动页面"
                  title="选择下次打开预览时默认进入的页面，保存后生效"
                  value={values.startPage}
                  onChange={(e) => change({ startPage: e.target.value })}
                >
                  {pageNames.map((name) => (
                    <option key={name} value={name}>
                      {name}
                    </option>
                  ))}
                </select>
              </div>
              <div className="cfg-row">
                <div>
                  <h3>每日巡检时段</h3>
                  <p>北京时间，仅支持同一天内的时段。</p>
                </div>
                <div className="cfg-tools">
                  <input
                    type="time"
                    title="开始时间"
                    aria-label="开始时间"
                    value={values.start}
                    onChange={(e) => change({ start: e.target.value })}
                  />
                  至
                  <input
                    type="time"
                    title="结束时间"
                    aria-label="结束时间"
                    value={values.end}
                    onChange={(e) => change({ end: e.target.value })}
                  />
                </div>
              </div>
              <div className="cfg-row">
                <div>
                  <h3>巡检频率</h3>
                  <p>从开始时间起按固定间隔执行。</p>
                </div>
                <label>
                  每{' '}
                  <input
                    type="number"
                    title="两次巡检间隔，输入整分钟"
                    aria-label="巡检频率"
                    value={values.frequency || ''}
                    min={1}
                    max={1440}
                    onChange={(e) => change({ frequency: +e.target.value })}
                  />{' '}
                  分钟
                </label>
              </div>
              <Switch
                label="按飞书排班执行"
                hint="开启后仅在上班日执行，每天核对一次排班。关闭后每天执行。"
                value={values.roster}
                change={(roster) => change({ roster })}
              >
                <FeishuQuick model={feishu} open={() => go(5)} />
              </Switch>
              <div className="cfg-strip">
                <AlarmClock size={18} />
                <span>
                  预计每个执行日巡检{' '}
                  <b>
                    {values.end > values.start && values.start && validInt(values.frequency, 1440)
                      ? Math.floor(
                          (Date.parse('2000-01-01T' + values.end + 'Z') -
                            Date.parse('2000-01-01T' + values.start + 'Z')) /
                            (60000 * values.frequency),
                        ) + 1
                      : '—'}
                  </b>{' '}
                  次
                </span>
                <button
                  type="button"
                  title="恢复 08:00 至 17:30、每 10 分钟及排班默认值，保存后生效"
                  onClick={() =>
                    change({
                      start: defaults.start,
                      end: defaults.end,
                      frequency: defaults.frequency,
                      roster: defaults.roster,
                    })
                  }
                >
                  恢复默认时段与排班
                </button>
              </div>
            </>
          )}
          {tab === 1 && (
            <>
              <div className="cfg-row">
                <div>
                  <h3>连续异常提醒阈值</h3>
                  <p>连续达到阈值后进入需关注。循环任务跳过 AI 和自动重试。</p>
                </div>
                <label>
                  <input
                    type="number"
                    title="连续异常次数"
                    aria-label="连续异常提醒阈值"
                    value={values.threshold || ''}
                    min={1}
                    max={1000}
                    onChange={(e) => change({ threshold: +e.target.value })}
                  />{' '}
                  次
                </label>
              </div>
              <Names names={values.loops} update={(loops) => change({ loops })} loop />
            </>
          )}
          {tab === 2 && (
            <>
              <div className="cfg-row">
                <div>
                  <h3>分析后端</h3>
                  <p>仅演示配置切换，不调用模型。</p>
                </div>
                <select
                  value={values.backend}
                  aria-label="分析后端"
                  title="选择模型后端，不自动切换"
                  onChange={(e) => change({ backend: e.target.value })}
                >
                  <option>本地 CLI</option>
                  <option>OpenAI 兼容 API</option>
                </select>
              </div>
              {api && (
                <label className="cfg-field">
                  Base URL
                  <input
                    type="url"
                    autoComplete="off"
                    spellCheck={false}
                    title="填写不带凭据和参数的 HTTPS 服务地址。本机可使用 HTTP。未保存的地址不保留到草稿"
                    placeholder="https://api.example.invalid/v1"
                    aria-label="Base URL"
                    value={values.apiUrl}
                    onChange={(e) => change({ apiUrl: e.target.value })}
                  />
                </label>
              )}
              <label className="cfg-field">
                模型名称
                <input
                  value={api ? values.apiModel : values.model}
                  aria-label="模型名称"
                  placeholder={api ? '服务商提供的模型名' : '本地 CLI 模型'}
                  title="分别保留本地 CLI 和兼容 API 的演示模型名"
                  onChange={(e) => change(api ? { apiModel: e.target.value } : { model: e.target.value })}
                />
              </label>
              {api && (
                <Credentials
                  key={revision + ':' + values.apiUrl}
                  mode="ai"
                  invalid={aiError}
                  model={values.apiModel}
                />
              )}
              <div className="cfg-prompt">
                <h3>附加提示词</h3>
                <p>模拟设置，仅填写分析偏好。</p>
                <textarea
                  placeholder="例如：先总结异常原因，再列出排查步骤。"
                  title="分析时使用的附加要求"
                  maxLength={1000}
                  value={values.prompt}
                  onChange={(e) => change({ prompt: e.target.value })}
                />
              </div>
            </>
          )}
          {tab === 3 && (
            <>
              <Switch
                label="允许 AI 自动重试"
                hint="仅模拟开关。运行中、高风险或证据不足时禁止自动重试。"
                value={values.auto}
                change={(auto) => change({ auto })}
              />
              {values.auto && (
                <div className="cfg-row">
                  <div>
                    <h3>最大自动重试次数</h3>
                    <p>每次均需重新分析最新异常和截图，手动重试另行确认。</p>
                  </div>
                  <select
                    title="每条异常最多自动重试几次"
                    value={values.max}
                    onChange={(e) => change({ max: +e.target.value })}
                  >
                    {[1, 2, 3].map((n) => (
                      <option key={n} value={n}>
                        {n} 次
                      </option>
                    ))}
                  </select>
                </div>
              )}
              <Switch
                label="高风险关键词保护"
                hint="匹配任务名时自动勾选下方名单。错误备注命中时仅拦截该次自动重试。"
                value={values.keywordGuard}
                change={(keywordGuard) => change({ keywordGuard })}
              />
              <Keywords words={values.keywords} update={(keywords) => change({ keywords })} />
              {!values.keywordGuard && (
                <p className="cfg-warn">关键词保护已关闭。下方只显示手动选择的保护范围。</p>
              )}
              <Names
                names={values.blocked}
                update={(blocked) => change({ blocked })}
                loop={false}
                keywords={values.keywordGuard ? values.keywords : []}
              />
            </>
          )}
          {tab === 4 && (
            <>
              <p>选择模拟巡检的数据来源。真实程序和浏览器插件设置均不会改变。</p>
              <div className="cfg-sources" role="radiogroup" aria-label="影刀连接方式">
                {connections.map(([value, label, hint]) => (
                  <label key={value} title={hint} className={values.connection === value ? 'cfg-active' : ''}>
                    <input
                      type="radio"
                      title={hint}
                      name="connection"
                      value={value}
                      checked={values.connection === value}
                      onChange={() => change({ connection: value })}
                      aria-label={label}
                    />
                    <strong>{label}</strong>
                    <small>{hint}</small>
                  </label>
                ))}
              </div>
              {values.connection === 'plugin' ? (
                <div className="cfg-strip">
                  <Cable size={17} />
                  计划超时建议需要控制台连接，写入与撤回仍需单独授权。
                </div>
              ) : (
                <div className="cfg-warn" role="status">
                  <AlertTriangle size={17} />
                  {values.connection === 'key'
                    ? '仅使用影刀 API Key 时，计划超时建议不可用。请改用插件实时连接。'
                    : '切换至备用 API Key 时，计划超时建议不可用。插件恢复后才能继续。'}
                </div>
              )}
              <Credentials key={revision + ':' + values.connection} mode={values.connection} />
              <PluginTools />
            </>
          )}
          {tab === 5 && <Feishu model={feishu} />}
        </section>
      </div>
    </div>
  )
}
