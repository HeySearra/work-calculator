import { useState } from 'react'
import { useStore } from '../store'
import { fmt, fmtN, appToday } from '../format'
import { LineChart } from '../components/Charts'
import { CalcInput } from '../components/CalcInput'
import { computeNet, type AccountItem, type Accounts } from '../model'
import { computeSaveTrack } from '../calc'

const GROUPS: { key: keyof ReturnType<typeof useStore.getState>['S']['accounts']; label: string; sign: 1 | -1 }[] = [
  { key: 'deposits', label: '存款类', sign: 1 },
  { key: 'invest', label: '投资类', sign: 1 },
  { key: 'funds', label: '公积金', sign: 1 },
  { key: 'social', label: '养老账户', sign: 1 },
  { key: 'debts', label: '负债', sign: -1 },
]

export function Assets() {
  const S = useStore((s) => s.S)
  const commit = useStore((s) => s.commit)

  const [gran, setGran] = useState<'day' | 'month' | 'year'>('month')
  const [selYear, setSelYear] = useState(() => appToday().getFullYear())

  const sums: Record<string, number> = {}
  GROUPS.forEach((g) => {
    sums[g.key] = S.accounts[g.key].reduce((a, b) => a + (b.b || 0), 0) * g.sign
  })

  const net = computeNet(S.accounts)
  const posTotal = GROUPS.filter((g) => g.sign > 0).reduce((a, g) => a + sums[g.key], 0)

  // 趋势图（按天 / 按月 / 按年 可变粒度）
  const todayY = appToday().getFullYear()
  const monthYears = Array.from(new Set(S.trend.map((t) => t.ym.slice(0, 4)))).sort()
  const dayYears = Array.from(new Set(S.trendDaily.map((t) => t.ymd.slice(0, 4)))).sort()
  const availYears = gran === 'day' ? dayYears : monthYears
  const minYear = availYears.length ? Number(availYears[0]) : todayY
  const maxYear = todayY // 不允许切到未来年
  const viewYear = Math.min(Math.max(selYear, minYear), maxYear)

  // 按粒度构建数据点（顺序索引，便于 x 轴与悬浮一一对应）
  let tData: { label: string; v: number; a?: number; d?: number }[] = []
  if (gran === 'day') {
    tData = S.trendDaily
      .filter((t) => t.ymd.startsWith(String(viewYear)))
      .sort((a, b) => a.ymd.localeCompare(b.ymd))
      .map((t) => ({ label: t.ymd, v: t.v, a: t.a, d: t.d }))
  } else if (gran === 'month') {
    tData = S.trend
      .filter((t) => t.ym.startsWith(String(viewYear)))
      .sort((a, b) => a.ym.localeCompare(b.ym))
      .map((t) => ({ label: t.ym, v: t.v, a: t.a, d: t.d }))
  } else {
    // 按年：每年取最后一个有数据的月份（年末净资产）
    const byYear: Record<string, { ym: string; v: number; a?: number; d?: number }> = {}
    for (const t of S.trend) {
      const y = t.ym.slice(0, 4)
      if (!byYear[y] || t.ym > byYear[y].ym) byYear[y] = t
    }
    tData = Object.keys(byYear).sort().map((y) => ({ label: y, v: byYear[y].v, a: byYear[y].a, d: byYear[y].d }))
  }

  const hasData = tData.length > 0
  const ys = tData.map((t) => t.v)
  const allV = hasData ? [...ys, net] : [net]
  const yMin = Math.min(...allV) * 0.95
  const yMax = Math.max(...allV) * 1.05
  const pts = tData.map((t, i) => [i, t.v] as [number, number])
  const xTicks = tData.map((t, i) => {
    if (gran === 'day') {
      const mm = t.label.slice(5, 7)
      const isFirstOfMonth = t.label.slice(8) === '01'
      return { x: i, text: isFirstOfMonth ? `${Number(mm)}月` : '' }
    } else if (gran === 'month') {
      return { x: i, text: t.label.slice(5) }
    }
    return { x: i, text: t.label }
  })

  function setItem(group: keyof Accounts, idx: number, patch: Partial<AccountItem>) {
    commit((d) => {
      const arr = d.accounts[group]
      arr[idx] = { ...arr[idx], ...patch }
    })
  }
  function addItem(group: keyof Accounts) {
    commit((d) => {
      const item: AccountItem = { n: '新账户', b: 0 }
      if (group === 'deposits' || group === 'debts') item.rate = 0
      if (group === 'debts') {
        item.month = 0
        item.remain = 0
      }
      d.accounts[group] = [...d.accounts[group], item]
    })
  }
  function removeItem(group: keyof Accounts, idx: number) {
    commit((d) => {
      d.accounts[group] = d.accounts[group].filter((_, i) => i !== idx)
    })
  }
  // 以今日净资产作为「年度存钱」对比起点（上一个基线日）
  function markToday() {
    commit((d) => { d.saveTrack.startNet = computeNet(d.accounts) })
  }
  // 金额为 0 时显示空（避免 number 输入框出现前缀 0）；其他值正常显示
  const showNum = (n?: number) => (n ? String(n) : '')

  // 较上月变化：当前值 - 上月趋势值（趋势最后一条为当前月）
  const prev = S.trend.length >= 2 ? S.trend[S.trend.length - 2] : null
  const debtTotal = Math.abs(sums.debts)
  const changeOf = (cur: number, key: 'v' | 'a' | 'd'): number | null => {
    if (!prev) return null
    const val = prev[key]
    if (val == null) return null
    return cur - val
  }
  const netChange = changeOf(net, 'v')
  const assetChange = changeOf(posTotal, 'a')
  const debtChange = changeOf(debtTotal, 'd')
  const fmtChange = (change: number | null, debtMode = false) => {
    if (change === null) return '暂无历史对比'
    // 负债用反向箭头：减少/持平显示 ↓（意为减少），只有真的增加才显示 ↑
    const arrow = debtMode ? (change > 0 ? '↑' : '↓') : (change >= 0 ? '↑' : '↓')
    const sign = change >= 0 ? '+' : ''
    return `${arrow} 较上月 ${sign}${fmt(change)}`
  }

  // 年度存钱追踪
  const sv = S.saveTrack
  const svCalc = computeSaveTrack(sv.target, sv.baselineMD, sv.startNet, sv.snapshots, net, appToday())
  const fmtMD = (d: Date) => `${d.getFullYear()}年${d.getMonth() + 1}月${d.getDate()}日`

  return (
    <div>
      <div className="asset-summary">
        <div className="asset-card">
          <div className="asset-lbl">净资产</div>
          <div className="asset-big tnum">{fmt(net)}</div>
          <div className="asset-change">{fmtChange(netChange)}</div>
        </div>
        <div className="asset-card">
          <div className="asset-lbl">总资产</div>
          <div className="asset-big tnum up">{fmt(posTotal)}</div>
          <div className="asset-change">{fmtChange(assetChange)}</div>
        </div>
        <div className="asset-card">
          <div className="asset-lbl">总负债</div>
          <div className="asset-big tnum down">{fmt(debtTotal)}</div>
          <div className="asset-change">{fmtChange(debtChange, true)}</div>
        </div>
      </div>

      {/* 年度存钱区块 */}
      <div className="card" style={{ marginBottom: 14 }}>
        <h3 style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
          <span>年度存钱</span>
          <span className="badge" style={{ fontSize: 12, fontWeight: 500 }}>
            周期 {fmtMD(svCalc.prevBaseline)} → {fmtMD(svCalc.nextBaseline)}
          </span>
        </h3>

        <div className="asset-summary" style={{ marginBottom: 12 }}>
          <div className="asset-card">
            <div className="asset-lbl">本周期已存</div>
            <div className="asset-big tnum">{fmt(svCalc.saved)}</div>
            <div className="asset-change">起点 {fmt(svCalc.startNet)}</div>
          </div>
          <div className="asset-card">
            <div className="asset-lbl">目标完成度</div>
            <div className="asset-big tnum" style={{ color: svCalc.pct >= 1 ? 'var(--up)' : 'var(--text)' }}>
              {(svCalc.pct * 100).toFixed(1)}%
            </div>
            <div className="asset-change">目标 {fmt(svCalc.target)}</div>
          </div>
          <div className="asset-card">
            <div className="asset-lbl">还差多少</div>
            <div className="asset-big tnum">{fmt(svCalc.remainMoney)}</div>
            <div className="asset-change">距下一基线日 {svCalc.remainDays} 天</div>
          </div>
        </div>

        {/* 双进度条：时间进度 vs 存钱进度 */}
        <div style={{ marginBottom: 12 }}>
          <div className="sv-row">
            <span className="sv-row-lbl">时间进度</span>
            <div className="progress"><div className="fill" style={{ width: `${svCalc.timePct * 100}%`, background: 'var(--text-3)' }} /></div>
            <span className="sv-row-val tnum">{(svCalc.timePct * 100).toFixed(0)}%</span>
          </div>
          <div className="sv-row">
            <span className="sv-row-lbl">存钱进度</span>
            <div className="progress"><div className="fill" style={{ width: `${Math.min(100, svCalc.pct * 100)}%`, background: svCalc.pct >= 1 ? 'var(--up)' : 'var(--brand)' }} /></div>
            <span className="sv-row-val tnum">{(svCalc.pct * 100).toFixed(1)}%</span>
          </div>
        </div>

        <div className="hint" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
          <span>
            为达目标，剩余每月需净存 <b className="tnum">{fmt(svCalc.monthlyNeed)}</b>
            （还剩 {svCalc.remainMonths.toFixed(1)} 个月）
          </span>
          <button className="btn ghost" style={{ padding: '6px 12px', fontSize: 12 }} onClick={markToday}>
            以今日为起点打点
          </button>
        </div>
      </div>

      <div className="card" style={{ marginBottom: 14 }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, marginBottom: 10, flexWrap: 'nowrap' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <span style={{ fontSize: 13, color: 'var(--text-2)', marginRight: 2 }}>资产趋势</span>
            <button className={`btn ${gran === 'day' ? 'primary' : 'ghost'}`} style={{ flex: '0 0 auto', padding: '6px 14px' }} onClick={() => setGran('day')}>按天</button>
            <button className={`btn ${gran === 'month' ? 'primary' : 'ghost'}`} style={{ flex: '0 0 auto', padding: '6px 14px' }} onClick={() => setGran('month')}>按月</button>
            <button className={`btn ${gran === 'year' ? 'primary' : 'ghost'}`} style={{ flex: '0 0 auto', padding: '6px 14px' }} onClick={() => setGran('year')}>按年</button>
          </div>
          {gran !== 'year' ? (
            <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
              <button className="btn ghost" style={{ flex: '0 0 auto', padding: '6px 12px' }} disabled={viewYear <= minYear} onClick={() => setSelYear(viewYear - 1)}>‹</button>
              <span className="tnum" style={{ minWidth: 56, textAlign: 'center', fontSize: 13 }}>{viewYear} 年</span>
              <button className="btn ghost" style={{ flex: '0 0 auto', padding: '6px 12px' }} disabled={viewYear >= maxYear} onClick={() => setSelYear(viewYear + 1)}>›</button>
            </div>
          ) : (
            <span style={{ fontSize: 12, color: 'var(--text-2)' }}>历史所有年份</span>
          )}
        </div>
        {hasData ? (
          <LineChart
            width={1100} height={240}
            x0={0} x1={Math.max(0, tData.length - 1)}
            yMin={yMin} yMax={yMax}
            series={[{ points: pts, color: 'var(--brand)', fill: true }]}
            xTicks={xTicks}
            yFormat={(n) => fmtN(n / 10000, 1) + 'w'}
            tooltip={(x) => {
              const i = Math.max(0, Math.min(tData.length - 1, Math.round(x)))
              const t = tData[i]
              if (!t) return ''
              const lines = [`${t.label}`]
              lines.push(`净资产 ${fmt(t.v)}`)
              if (t.a != null) lines.push(`总资产 ${fmt(t.a)}`)
              if (t.d != null) lines.push(`总负债 ${fmt(t.d)}`)
              const prevT = i > 0 ? tData[i - 1] : null
              if (prevT) {
                const delta = t.v - prevT.v
                const unit = gran === 'day' ? '较昨日' : gran === 'month' ? '较上月' : '较去年'
                lines.push(`${unit} ${delta >= 0 ? '+' : ''}${fmt(delta)}`)
              } else {
                lines.push(gran === 'year' ? '首年数据' : gran === 'day' ? '首日数据' : '首月数据')
              }
              return lines.join('\n')
            }}
          />
        ) : (
          <div className="hint" style={{ textAlign: 'center', padding: '48px 0' }}>
            该粒度下暂无数据{gran === 'day' ? '（每日数据从你打开本应用之日起逐日记录）' : ''}
          </div>
        )}
      </div>

      <div className="grid">
        {GROUPS.map((g) => (
          <div className="card acct-card" key={g.key}>
            <h3 style={{ display: 'flex', justifyContent: 'space-between' }}>
              <span>{g.label} <span className="badge">{fmt(sums[g.key])}</span></span>
              <button className="icon-btn" onClick={() => addItem(g.key)} title="新增">＋</button>
            </h3>
            <div className="list">
              {S.accounts[g.key].map((a, idx) => (
                <div className="acct-item" key={idx}>
                  <div className="acct-name-row">
                    <label className="fld">
                      <span>账户名称</span>
                      <input
                        value={a.n}
                        onChange={(e) => setItem(g.key, idx, { n: e.target.value })}
                        placeholder="例如：招商银行活期"
                      />
                    </label>
                    <button className="icon-btn acct-del" onClick={() => removeItem(g.key, idx)} title="删除">×</button>
                  </div>
                  <div className="fld-row">
                    <label className="fld">
                      <span>金额</span>
                      <CalcInput
                        value={a.b}
                        display={showNum}
                        onCommit={(n) => setItem(g.key, idx, { b: n })}
                        placeholder="0"
                      />
                    </label>
                    {a.rate != null && (
                      <label className="fld">
                        <span>年利率%</span>
                        <CalcInput
                          value={a.rate}
                          display={showNum}
                          onCommit={(n) => setItem(g.key, idx, { rate: n })}
                          placeholder="0"
                        />
                      </label>
                    )}
                    {g.key === 'debts' && (
                      <>
                        <label className="fld">
                          <span>月供</span>
                          <CalcInput
                            value={a.month}
                            display={showNum}
                            onCommit={(n) => setItem(g.key, idx, { month: n })}
                            placeholder="0"
                          />
                        </label>
                        <label className="fld">
                          <span>剩余月数</span>
                          <CalcInput
                            value={a.remain}
                            display={showNum}
                            onCommit={(n) => setItem(g.key, idx, { remain: n })}
                            placeholder="0"
                          />
                        </label>
                      </>
                    )}
                  </div>
                </div>
              ))}
              {S.accounts[g.key].length === 0 && <div className="hint" style={{ padding: '6px 0' }}>暂无，点 ＋ 添加</div>}
            </div>
          </div>
        ))}
      </div>
    </div>
  )
}
