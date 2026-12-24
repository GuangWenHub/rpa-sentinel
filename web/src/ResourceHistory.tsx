import { useState } from 'react'
import { Cpu, MemoryStick } from 'lucide-react'
import { useQuery } from './LiveRecords'
import { usePreference } from './viewCache'

type Point = { bucket: number; first: number; last: number; count: number; average: number; peak: number }
type Series = { count: number; peak: number; average: number; peakAt: number; points: Point[] }
type Report = { start: number; end: number; step: number; cpu: Series; memory: Series }
const ranges = [1, 6, 24, 168]
const timeLabel = (seconds: number, exact = false) => {
  const d = new Date(seconds * 1000)
  const pair = (v: number) => String(v).padStart(2, '0')
  return (
    pair(d.getMonth() + 1) +
    '/' +
    pair(d.getDate()) +
    ' ' +
    pair(d.getHours()) +
    ':' +
    pair(d.getMinutes()) +
    (exact ? ':' + pair(d.getSeconds()) : '')
  )
}

function Plot({ report, metric }: { report: Report; metric: 'cpu' | 'memory' }) {
  const [hover, highlight] = useState<number>()
  const cpu = metric === 'cpu'
  const Icon = cpu ? Cpu : MemoryStick
  const name = cpu ? 'CPU 占用' : '工作集内存'
  const { peak, average, peakAt, count, points } = report[metric]
  const fmt = (n: number) =>
    cpu ? (n > 0 && n < 0.01 ? '<0.01' : n.toFixed(2)) + '%' : n.toFixed(1) + ' MiB'
  const { end, step, start } = report
  const width = end - start
  const unit = cpu ? 0.01 : 1
  const max = Math.ceil((Math.max(unit, peak || 0) * 1.05) / (3 * unit)) * 3 * unit
  const x = (p: Point) => (100 * (p.bucket + 0.5) * step) / width
  const y = (value: number) => 98 - (96 * value) / max
  const groups: Point[][] = []
  for (const p of points) {
    const last = groups.at(-1)?.at(-1)
    if (!last || last.bucket + 1 !== p.bucket || p.first - last.last > 90) groups.push([])
    groups.at(-1)!.push(p)
  }
  const selected = points.find((p) => p.bucket === hover)
  const peakPoint = points.find((p) => p.first <= peakAt && p.last >= peakAt)
  const long = width > 86400
  const label = (v: number) => timeLabel(v).slice(long ? 0 : 6, long ? 5 : 11)
  return (
    <article className={'res-chart card ' + (cpu ? 'green' : 'blue')}>
      <header>
        <h3>
          <Icon size={17} />
          {name}
        </h3>
        <small>{count.toLocaleString()} 次采样</small>
      </header>
      {count ? (
        <>
          <div className="res-values">
            <div>
              <small>平均值</small>
              <strong>{fmt(average)}</strong>
            </div>
            <div>
              <small>最高值 · {timeLabel(peakAt, true)}</small>
              <strong>{fmt(peak)}</strong>
            </div>
          </div>
          <div
            className="res-plot"
            role="img"
            aria-label={
              name + '平均 ' + fmt(average) + '，峰值 ' + fmt(peak) + '，发生在 ' + timeLabel(peakAt, true)
            }
            onMouseMove={(e) => {
              const box = e.currentTarget.getBoundingClientRect()
              highlight(Math.floor((((e.clientX - box.left) / box.width) * width) / step))
            }}
            onMouseLeave={() => highlight(undefined)}
          >
            {[0, 1, 2, 3].map((i) => (
              <span className="res-scale" key={i} style={{ top: 2 + 32 * i + '%' }}>
                {cpu ? (((3 - i) * max) / 3).toFixed(2) + '%' : Math.round(((3 - i) * max) / 3)}
              </span>
            ))}
            <svg
              width="100%"
              height="100%"
              viewBox="0 0 100 100"
              preserveAspectRatio="none"
              aria-hidden="true"
            >
              <defs>
                <linearGradient id={'res-' + metric} x1="0" y1="0" x2="0" y2="1">
                  <stop stopColor="currentColor" stopOpacity=".23" />
                  <stop offset="1" stopColor="currentColor" stopOpacity=".015" />
                </linearGradient>
              </defs>
              {[0, 1, 2, 3].map((i) => (
                <line
                  key={i}
                  x1="0"
                  x2="100"
                  y1={i * 32 + 2}
                  y2={i * 32 + 2}
                  stroke="var(--line)"
                  strokeDasharray="3 4"
                  vectorEffect="non-scaling-stroke"
                />
              ))}
              {groups.map((g) => {
                const line = (key: 'peak' | 'average') => g.map((p) => x(p) + ',' + y(p[key])).join(' ')
                return (
                  <g key={g[0].bucket}>
                    <polygon
                      fill={'url(#res-' + metric + ')'}
                      points={x(g[0]) + ',100 ' + line('average') + ' ' + x(g.at(-1)!) + ',100'}
                    />
                    {step > 30 && (
                      <polyline
                        fill="none"
                        stroke="currentColor"
                        strokeWidth="1.3"
                        strokeDasharray="3 3"
                        opacity=".65"
                        vectorEffect="non-scaling-stroke"
                        points={line('peak')}
                      />
                    )}
                    <polyline
                      fill="none"
                      stroke="currentColor"
                      strokeWidth="2"
                      strokeLinejoin="round"
                      vectorEffect="non-scaling-stroke"
                      points={line('average')}
                    />
                  </g>
                )
              })}
            </svg>
            {groups
              .filter((g) => g.length === 1)
              .map(([p]) => (
                <i key={p.bucket} style={{ left: x(p) + '%', top: y(p.average) + '%' }} />
              ))}
            {peakPoint && <i className="res-peak" style={{ left: x(peakPoint) + '%', top: y(peak) + '%' }} />}
            {hover !== undefined && (
              <>
                <div className="res-cross" style={{ left: (((hover + 0.5) * step) / width) * 100 + '%' }} />
                <div className="res-tip" style={hover * step > width / 2 ? { left: 4 } : { right: 4 }}>
                  {selected ? (
                    <>
                      {timeLabel(selected.first, true)}
                      {selected.last !== selected.first
                        ? ' – ' +
                          timeLabel(selected.last, true).slice(
                            timeLabel(selected.first).slice(0, 5) === timeLabel(selected.last).slice(0, 5)
                              ? 6
                              : 0,
                          )
                        : ''}
                      <br />
                      均值 {fmt(selected.average)} · 峰值 {fmt(selected.peak)}
                    </>
                  ) : (
                    timeLabel(start + hover * step, true) + ' · 无采样'
                  )}
                </div>
              </>
            )}
          </div>
          <div className="res-axis">
            {[0, 1, 2, 3, 4].map((i) => (
              <span key={i}>{label(start + (width * i) / 4)}</span>
            ))}
          </div>
        </>
      ) : (
        <div className="res-empty">{cpu ? '等待两个连续采样点计算 CPU 占用' : '所选时段暂无内存采样'}</div>
      )}
    </article>
  )
}

export function ResourceHistory({ stamp, problem }: { stamp: number; problem: string }) {
  const [hours, set] = usePreference('resourceHours', 1)
  const { data, error, pending } = useQuery<Report>('resource-history', { hours }, stamp)
  return (
    <section className="resources" aria-label="资源历史" aria-busy={pending}>
      <div className="res-bar">
        <h2>资源趋势</h2>
        <div role="group" aria-label="资源统计时段">
          {ranges.map((n) => {
            const text = n === 168 ? '近 7 天' : '近 ' + n + ' 小时'
            return (
              <button
                key={n}
                aria-pressed={hours === n}
                title={'查看' + text + '内的有效采样'}
                onClick={() => set(n)}
              >
                {text}
              </button>
            )
          })}
        </div>
      </div>
      {(error || problem) && <p role="alert">{error || problem}</p>}
      {data ? (
        <div className="res-grid">
          <Plot report={data} metric="memory" />
          <Plot report={data} metric="cpu" />
        </div>
      ) : (
        pending && <p>读取本机采样中…</p>
      )}
      <p>
        后台每 30 秒采样，近 7 天保存在本机。CPU 按采样间隔计算，峰值取最高一次采样。
        {data && data.step > 30 ? '实线为分段均值，虚线为分段峰值。' : ''}无采样时留空。
      </p>
    </section>
  )
}
