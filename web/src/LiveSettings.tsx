import { useEffect, useRef, useState } from 'react'
import {
  AlarmClock,
  AlertTriangle,
  BadgeCheck,
  Bot,
  Cable,
  CalendarDays,
  Database,
  Check,
  ChevronRight,
  ListChecks,
  RotateCcw,
  ShieldCheck,
} from 'lucide-react'
import Feishu, { FeishuQuick, type FeishuModel } from './Feishu'
import { PluginTools, Switch, Keywords, Names } from './SettingsControls'
import { pluginVersion } from './plugin'
import { LocalCache } from './LocalCache'
import { peek, remember } from './viewCache'
import './settings.css'
import './live-settings.css'

export type ConsoleProps = {
  api: <T>(route: string, body?: Record<string, unknown>) => Promise<T>
  notify: (s: string) => void
  refresh: () => void
}
type Options = {
  yingdao_connection: 'plugin' | 'key' | 'fallback'
  web_start_page: string
  start_time: string
  end_time: string
  frequency_minutes: number
  recovery_batch_size: number
  loop_error_threshold: number
  read_roster: boolean
  ai_backend: 'api' | 'cli'
  ai_api_base_url: string
  ai_api_model: string
  codex_model: string
  ai_auto_retry: boolean
  max_auto_retries: number
  retry_timeout_minutes: number
  block_if_same_task_running: boolean
  block_high_risk_keywords: boolean
  block_if_evidence_insufficient: boolean
  require_recent_success: boolean
  retry_block_keywords: string[]
  loop_task_names: string[]
  retry_blacklist: string[]
}
type Snapshot = {
  revision: string
  values: Options
  names: string[]
  autoLoops: string[]
  models: string[]
  defaultWords: string[]
  shadowReady: boolean
  publicCloud: boolean
  warnings?: string[]
}

const pages = [
  '运行看板',
  '异常管理',
  '执行记录',
  '系统监控',
  '机器人状态',
  '运行统计',
  '计划超时建议',
  '巡检设置',
]
const modes: [Options['yingdao_connection'], string, string][] = [
  ['plugin', '插件实时连接', '通过配套浏览器插件获取控制台记录'],
  ['key', '仅使用影刀 API Key', '使用影刀公有云 OpenAPI'],
  ['fallback', '插件优先，API Key 备用', '插件断开时用 Key 继续基础巡检'],
]
const tabs = ['巡检计划', '循环任务', 'AI 分析', '重试保护', '影刀连接', '飞书连接', '本地缓存']
const icons = [AlarmClock, ListChecks, Bot, ShieldCheck, Cable, CalendarDays, Database]
const guards = [
  ['block_if_same_task_running', '同名任务正在运行', '避免多个执行同时处理同一业务。'],
  ['block_if_evidence_insufficient', '证据不足时拦截', '模型不能确认时，交由人工判断。'],
  ['require_recent_success', '近期成功记录', '同名任务此前三次至少要有一次成功。'],
  ['block_high_risk_keywords', '高风险关键词保护', '按任务名自动勾选。错误备注命中时只拦截当次重试。'],
] as const
const message = (e: unknown) => (e instanceof Error ? e.message : '操作失败，请重新加载后核对。')

function NumberRow({
  label,
  hint,
  value,
  max,
  set,
}: {
  label: string
  hint: string
  value: number
  max: number
  set: (n: number) => void
}) {
  return (
    <div className="cfg-row">
      <div>
        <h3>{label}</h3>
        <p>{hint}</p>
      </div>
      <input
        type="number"
        aria-label={label}
        title={hint + ' 范围 1 至 ' + max}
        value={Number.isFinite(value) ? value : ''}
        min={1}
        max={max}
        step={1}
        onChange={(e) => set(e.currentTarget.valueAsNumber)}
      />
    </div>
  )
}

export function LiveSettings({
  api,
  notify,
  refresh,
  feishu,
  section,
}: ConsoleProps & { feishu?: FeishuModel; section?: string }) {
  const [snapshot, setSnapshot] = useState<Snapshot | undefined>(
    () => peek<Snapshot>('settings', {}) ?? undefined,
  )
  const [draft, edit] = useState<Options | undefined>(() => snapshot?.values)
  const [tab, go] = useState(() => Math.max(0, tabs.indexOf(section || '')))
  const [busy, wait] = useState(true)
  const [error, warn] = useState('')
  const [tested, test] = useState(false)
  const [dirtyKey, markKey] = useState(false)
  const [reload, bump] = useState(0)
  const key = useRef<HTMLInputElement>(null)
  const shadowId = useRef<HTMLInputElement>(null)
  const shadowSecret = useRef<HTMLInputElement>(null)
  useEffect(() => {
    if (section) go(Math.max(0, tabs.indexOf(section)))
  }, [section])
  useEffect(() => {
    let current = true
    warn('')
    wait(true)
    api<Snapshot>('settings')
      .then((v) => {
        if (current) {
          remember('settings', {}, v)
          setSnapshot(v)
          edit(v.values)
          markKey(false)
          test(false)
        }
      })
      .catch((e) => {
        if (current) warn(message(e))
      })
      .finally(() => {
        if (current) wait(false)
      })
    return () => {
      current = false
    }
  }, [reload])
  const retry = (
    <button
      className="btn"
      title="放弃未保存的修改并重新读取本机设置"
      disabled={busy}
      onClick={() => {
        setSnapshot(undefined)
        bump((n) => n + 1)
      }}
    >
      重新加载
    </button>
  )
  if (!snapshot || !draft)
    return (
      <div className="page cfg">
        <div className="heading">
          <h1>巡检设置</h1>
          {error && retry}
        </div>
        <p role="status">{error || '正在读取本机配置…'}</p>
      </div>
    )
  const v = draft,
    saved = snapshot.values
  const apiMode = v.ai_backend === 'api'
  const dirty = dirtyKey || JSON.stringify(saved) !== JSON.stringify(v)
  const invalid =
    !v.start_time || !v.end_time || v.start_time >= v.end_time
      ? '请输入同日有效时段，结束时间须晚于开始时间。'
      : [
            [v.frequency_minutes, 1440],
            [v.recovery_batch_size, 1000],
            [v.loop_error_threshold, 1000],
            [v.max_auto_retries, 3],
            [v.retry_timeout_minutes, 1440],
          ].some(([n, max]) => !Number.isInteger(n) || n < 1 || n > max)
        ? '请按各项设定范围填写正整数。'
        : apiMode
          ? !v.ai_api_base_url.trim() || !v.ai_api_model.trim()
            ? '请填写 API 地址和模型名。'
            : ''
          : !v.codex_model.trim()
            ? '请填写 Codex 模型名。'
            : ''
  function change(patch: Partial<Options>) {
    edit({ ...v, ...patch })
    warn('')
    test(false)
  }
  function resetKey() {
    if (key.current) key.current.value = ''
    markKey(false)
    test(false)
  }
  async function initialize() {
    if (
      busy ||
      dirty ||
      !window.confirm(
        '使用已保存的本地 Codex 配置和脱敏样例初始化分析会话？成功后替换本机 .env 中的分析会话 ID。',
      )
    )
      return
    wait(true)
    warn('')
    try {
      const result = await api<{ message: string }>('init-ai', { confirmed: true })
      notify(result.message)
      bump((n) => n + 1)
    } catch (error) {
      warn(message(error))
    } finally {
      wait(false)
    }
  }
  async function submit(action: 'save' | 'test' | 'shadow') {
    if (busy || !snapshot) return
    wait(true)
    warn('')
    try {
      if (action === 'test') {
        await api('test-ai', {
          base: v.ai_api_base_url,
          model: v.ai_api_model,
          key: key.current?.value || '',
        })
        test(true)
        return
      }
      const payload =
        action === 'shadow'
          ? { shadow: { id: shadowId.current?.value || '', secret: shadowSecret.current?.value || '' } }
          : { values: v, key: apiMode ? key.current?.value || '' : '' }
      const next = await api<Snapshot>('save-settings', { revision: snapshot.revision, ...payload })
      remember('settings', {}, next)
      setSnapshot(next)
      edit(next.values)
      resetKey()
      if (shadowId.current) shadowId.current.value = ''
      if (shadowSecret.current) shadowSecret.current.value = ''
      notify(
        action === 'shadow' ? '影刀凭据已更新，下一次连接时使用。' : '已保存本机设置，巡检时间已重新计算。',
      )
      refresh()
    } catch (e) {
      warn(message(e))
    } finally {
      wait(false)
    }
  }
  return (
    <div className="page cfg ls-root">
      <div className="heading">
        <div>
          <h1>巡检设置</h1>
          <p>保存后重新计算下次巡检。影刀凭据单独保存。</p>
        </div>
        <div className="actions">
          <span className={dirty ? 'cfg-dirty' : 'cfg-saved'} role="status">
            {dirty ? (
              <>
                <AlertTriangle size={15} />
                有未保存修改
              </>
            ) : (
              <>
                <BadgeCheck size={16} />
                已保存
              </>
            )}
          </span>
          <button
            type="button"
            className="btn"
            title="还原上次读取的巡检设置，清空新填的 API Key"
            disabled={!dirty || busy}
            onClick={() => {
              edit(saved)
              resetKey()
              warn('')
            }}
          >
            <RotateCcw size={15} />
            还原
          </button>
          <button
            type="button"
            title={invalid || '保存所有巡检设置，不会更新影刀凭据'}
            className="btn primary"
            disabled={busy || !dirty || !!invalid}
            onClick={() => submit('save')}
          >
            <Check size={16} />
            保存设置
          </button>
        </div>
      </div>
      {(error || invalid) && (
        <div className="cfg-error" role="alert">
          <AlertTriangle size={16} />
          {error || invalid}
          {error && retry}
        </div>
      )}
      {snapshot.warnings?.map((w) => (
        <p role="status" className="cfg-strip" key={w}>
          {w}
        </p>
      ))}
      <div className="cfg-layout">
        <div className="cfg-side card">
          {tabs.map((label, i) => {
            const Icon = icons[i]
            return (
              <button
                key={label}
                title={'查看' + label}
                disabled={busy}
                aria-pressed={tab === i}
                onClick={() => {
                  go(i)
                  warn('')
                }}
              >
                <Icon size={17} />
                {label}
                <ChevronRight size={14} />
              </button>
            )
          })}
          <div className="cfg-summary">
            <small>已保存的巡检安排</small>
            <b>
              {saved.start_time} – {saved.end_time}
            </b>
            <p>
              {saved.read_roster ? '按排班执行' : '每天执行'} · 每 {saved.frequency_minutes} 分钟
            </p>
          </div>
        </div>
        <fieldset className="card cfg-panel" disabled={busy}>
          <h2>{tabs[tab]}</h2>
          {tab === 0 && (
            <>
              <div className="cfg-row">
                <div>
                  <h3>启动页面</h3>
                  <p>下次打开正式控制台时生效。</p>
                </div>
                <select
                  title="选择默认打开的页面"
                  aria-label="启动页面"
                  value={v.web_start_page}
                  onChange={(e) => change({ web_start_page: e.target.value })}
                >
                  {pages.map((p) => (
                    <option key={p}>{p}</option>
                  ))}
                </select>
              </div>
              <div className="cfg-row">
                <div>
                  <h3>每日巡检时段</h3>
                  <p>使用本机时间，仅支持同一天内的时段。</p>
                </div>
                <div className="cfg-tools">
                  <input
                    aria-label="开始时间"
                    title="到达开始时间后按频率巡检"
                    type="time"
                    value={v.start_time}
                    onChange={(e) => change({ start_time: e.target.value })}
                  />
                  至
                  <input
                    aria-label="结束时间"
                    title="超过结束时间后不再触发新的定时巡检"
                    type="time"
                    value={v.end_time}
                    onChange={(e) => change({ end_time: e.target.value })}
                  />
                </div>
              </div>
              <NumberRow
                label="巡检频率"
                hint="每隔多少分钟检查一次，支持 1 至 1440 分钟。"
                max={1440}
                value={v.frequency_minutes}
                set={(n) => change({ frequency_minutes: n })}
              />
              <Switch
                label="按飞书排班执行"
                hint="开启后每天核对一次排班，关闭后每天按时段执行。"
                value={v.read_roster}
                change={(read_roster) => change({ read_roster })}
              >
                {feishu && <FeishuQuick model={feishu} open={() => go(5)} />}
              </Switch>
              <NumberRow
                label="异常核对批量"
                hint="单批最多核对多少条待处理记录，范围 1 至 1000。"
                max={1000}
                value={v.recovery_batch_size}
                set={(n) => change({ recovery_batch_size: n })}
              />
            </>
          )}
          {tab === 1 && (
            <>
              <NumberRow
                label="连续异常阈值"
                hint="同一任务和应用连续异常达到该次数后提醒。循环任务不做 AI 分析或自动重试。"
                max={1000}
                value={v.loop_error_threshold}
                set={(n) => change({ loop_error_threshold: n })}
              />
              <Names
                tasks={snapshot.names}
                fixedLoops={snapshot.autoLoops}
                names={v.loop_task_names}
                update={(loop_task_names) => change({ loop_task_names })}
                loop
              />
            </>
          )}
          <div hidden={tab !== 2}>
            <div className="cfg-row">
              <div>
                <h3>分析后端</h3>
                <p>异常分析与超时建议共用。连接失败时不会自动切换。</p>
              </div>
              <select
                title="选择统一 AI 分析后端"
                aria-label="分析后端"
                value={v.ai_backend}
                onChange={(e) => {
                  resetKey()
                  change({ ai_backend: e.target.value as Options['ai_backend'] })
                }}
              >
                <option value="cli">本地 CLI</option>
                <option value="api">OpenAI 兼容 API</option>
              </select>
            </div>
            {apiMode ? (
              <div className="cfg-test">
                <p>分析会向所选服务发送相关任务、摘要和可用截图。仅使用受信任的模型服务。</p>
                <label className="cfg-field">
                  Base URL
                  <input
                    type="url"
                    spellCheck={false}
                    autoComplete="off"
                    title="HTTPS 服务地址，本机地址也可使用 HTTP"
                    placeholder="https://example.com/v1"
                    value={v.ai_api_base_url}
                    onChange={(e) => {
                      resetKey()
                      change({ ai_api_base_url: e.target.value })
                    }}
                  />
                </label>
                <label className="cfg-field">
                  API Key
                  <input
                    ref={key}
                    type="password"
                    autoComplete="new-password"
                    maxLength={2560}
                    title="已有密钥不会回显，修改服务地址后请检查对应凭据"
                    placeholder="留空沿用此地址在 Windows 中的凭据"
                    onChange={(e) => {
                      markKey(!!e.target.value)
                      test(false)
                    }}
                  />
                </label>
                <label className="cfg-field">
                  模型名
                  <input
                    type="text"
                    autoComplete="off"
                    spellCheck={false}
                    title="服务商提供的 Chat Completions 模型标识"
                    value={v.ai_api_model}
                    onChange={(e) => change({ ai_api_model: e.target.value })}
                  />
                </label>
                <div className="cfg-tools">
                  <button
                    type="button"
                    className="btn"
                    title="仅发送无业务内容的最小请求，不保存凭据"
                    onClick={() => submit('test')}
                  >
                    测试连接
                  </button>
                  <span role="status" className={tested ? 'cfg-pass' : ''}>
                    {tested
                      ? '连接通过，模型已返回文本。'
                      : '测试不会发送业务内容。保存后密钥进入 Windows 凭据管理器。'}
                  </span>
                </div>
              </div>
            ) : (
              <>
                <label className="cfg-field">
                  Codex 模型
                  <input
                    list="ls-models"
                    title="选择已发现的模型或输入完整标识"
                    spellCheck={false}
                    value={v.codex_model}
                    onChange={(e) => change({ codex_model: e.target.value })}
                  />
                </label>
                <datalist id="ls-models">
                  {snapshot.models.map((m) => (
                    <option value={m} key={m} />
                  ))}
                </datalist>
                <div className="cfg-row">
                  <p>模型候选来自本机 Codex 缓存。请先保存配置，再初始化会话。</p>
                  <button
                    className="btn"
                    title="确认后使用已保存的本地模型初始化会话"
                    disabled={dirty}
                    onClick={initialize}
                  >
                    初始化分析会话
                  </button>
                </div>
              </>
            )}
          </div>
          {tab === 3 && (
            <>
              <Switch
                label="AI 自动重试"
                hint="开启后，只有 AI 建议且满足全部已启用的保护条件才自动重试。"
                value={v.ai_auto_retry}
                change={(ai_auto_retry) => change({ ai_auto_retry })}
              />
              <NumberRow
                label="最大自动重试次数"
                hint="每条重试链 1 至 3 次，手动重试不会占用次数。"
                max={3}
                value={v.max_auto_retries}
                set={(n) => change({ max_auto_retries: n })}
              />
              <NumberRow
                label="自动重试超时（预留）"
                hint="单位为分钟。仅保存策略值，当前不会据此停止影刀任务。"
                max={1440}
                value={v.retry_timeout_minutes}
                set={(n) => change({ retry_timeout_minutes: n })}
              />
              {guards.map(([k, label, hint]) => (
                <Switch key={k} label={label} hint={hint} value={v[k]} change={(n) => change({ [k]: n })} />
              ))}
              <Keywords
                defaultWords={snapshot.defaultWords}
                words={v.retry_block_keywords}
                update={(retry_block_keywords) => change({ retry_block_keywords })}
              />
              <Names
                tasks={snapshot.names}
                names={v.retry_blacklist}
                loop={false}
                keywords={v.block_high_risk_keywords ? v.retry_block_keywords : []}
                update={(retry_blacklist) => change({ retry_blacklist })}
              />
            </>
          )}
          {tab === 4 && (
            <>
              <div className="cfg-sources" role="radiogroup" aria-label="影刀连接方式">
                {modes.map(([value, label, hint]) => (
                  <label
                    key={value}
                    title={hint}
                    className={v.yingdao_connection === value ? 'cfg-active' : ''}
                  >
                    <input
                      type="radio"
                      title={hint}
                      name="connection"
                      value={value}
                      checked={v.yingdao_connection === value}
                      onChange={() => change({ yingdao_connection: value })}
                      aria-label={label}
                    />
                    <b>{label}</b>
                    <small>{hint}</small>
                  </label>
                ))}
              </div>
              {v.yingdao_connection === 'key' ? (
                <p className="cfg-warn">仅使用影刀 API Key 时，计划超时建议和跨执行 ID 核对不可用。</p>
              ) : (
                <div className="cfg-strip">
                  <p>
                    请安装 {pluginVersion} 或更新版，在配套插件中开启自动连接，并勾选「允许读取巡检历史」。插件读取执行信息及简短摘要，不传递截图链接。计划写入与跨执行
                    ID 核对需手动授权。
                  </p>
                  <p>
                    {v.yingdao_connection === 'plugin'
                      ? '仅使用插件时无法补取异常截图，插件断开将暂停本轮巡检。'
                      : '缺图时用备用 Key 核对同一次失败并下载原图。插件断开时可继续基础巡检，计划超时建议需等插件恢复。'}
                  </p>
                </div>
              )}
              <p>机器人列表、停止、重试和再次执行另需影刀 API Key。备用 API 与浏览器请使用同一企业。</p>
              <div className="cfg-test">
                <h3>公有云凭据 · {snapshot.shadowReady ? '已配置' : '待配置'}</h3>
                <p>已有值不会显示。更新时同时替换本机 .env 中的 ID 和 Secret，保留其他变量。</p>
                <div className="cfg-keys">
                  <label>
                    Access Key ID
                    <input
                      type="password"
                      autoComplete="new-password"
                      ref={shadowId}
                      title="填写新影刀公有云 Access Key ID"
                    />
                  </label>
                  <label>
                    Access Key Secret
                    <input
                      type="password"
                      autoComplete="new-password"
                      ref={shadowSecret}
                      title="填写配套 Secret，不会回显现有值"
                    />
                  </label>
                </div>
                {!snapshot.publicCloud && (
                  <p className="cfg-warn">本机服务地址不属于公有云，请先核对 .env。</p>
                )}
                {dirty && <p className="cfg-warn">请先保存或还原其他设置，再更新影刀凭据。</p>}
                <div className="cfg-tools">
                  <button
                    className="btn"
                    disabled={dirty || !snapshot.publicCloud}
                    title="仅更新本机影刀公有云两项凭据"
                    onClick={() => {
                      if (
                        window.confirm(
                          '确认替换本机 .env 中的影刀公有云 ID 和 Secret？下一次连接将使用新凭据。',
                        )
                      )
                        submit('shadow')
                    }}
                  >
                    更新影刀凭据
                  </button>
                </div>
              </div>
              <PluginTools
                detect={() => api<{ version: string; patrol: boolean }>('plugin-version').finally(refresh)}
              />
            </>
          )}
          {tab === 5 &&
            (feishu?.connected ? (
              <Feishu model={feishu} />
            ) : (
              <p className="cfg-warn">连接本机服务后可检测飞书 CLI 并查看排班。</p>
            ))}
          {tab === 6 && <LocalCache />}
        </fieldset>
      </div>
    </div>
  )
}
