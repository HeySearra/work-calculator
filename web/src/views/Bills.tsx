import {useState} from 'react'
import {categories, classify, history, type Bill} from '../bills/classify'
import './Bills.css'

const inputs = ['iCost 历史账单（可选）','支付宝明细','微信支付流水']
const read = async (file:File)=>new Uint8Array(await file.arrayBuffer())

export function Bills(){
  const [files,setFiles]=useState<(File|undefined)[]>([])
  const [bills,setBills]=useState<Bill[]>([])
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [filter,setFilter]=useState('待核对')
  const [query,setQuery]=useState('')
  const [mode,setMode]=useState<'icost'|'rules'>('icost')
  async function run(){
    if(!files[1]&&!files[2]) return
    setBusy(true)
    setError('')
    try {
      // iCost 历史账单可选：不传时退化为「仅关键词规则」模式
      const hist=files[0]?history(await read(files[0])):[]
      setMode(hist.length?'icost':'rules')
      const results:Bill[]=[]
      if(files[1]) results.push(classify(await read(files[1]),'支付宝',hist))
      if(files[2]) results.push(classify(await read(files[2]),'微信',hist))
      setBills(results)
      setQuery('')
      setFilter(results.some(b=>b.items.some(i=>i.review))?'待核对':'全部')
    } catch(e){setError(e instanceof Error?e.message:'请检查文件格式')}
    finally{setBusy(false)}
  }
  function download(b:Bill){
    try{
      const url=URL.createObjectURL(new Blob([new Uint8Array(b.save())]))
      const link=document.createElement('a')
      link.href=url
      link.download=files[b.platform==='微信'?2:1]!.name.replace(/(\.[^.]+)$/,'_已分类$1')
      link.click()
      setTimeout(()=>URL.revokeObjectURL(url),30000)
    }catch(e){setError(String(e))}
  }
  const rows=bills.flatMap(b=>b.items.map(i=>({b,i})))
  const visible=rows.filter(({i,b})=>(filter==='全部'||(filter==='待核对'?i.review:filter==='保留原值'?!i.cat:b.platform===filter)) &&
    [i.time,i.merchant,i.product,i.cat,i.old,i.amount].join(' ').includes(query.trim()))
  return <div className="bills">
    <section className="card">
      <h3>选择原始账单</h3>
      <div className="sub">文件只在当前浏览器处理，不会上传到服务器，离开页面后清空。iCost 历史账单为可选项：传入时优先用同笔/近期记录，不传时只用关键词规则。</div>
      <div className="bill-files">{inputs.map((label,k)=><label key={label}>
        <strong>{label}</strong> <small>{k===1?'CSV':'XLSX'}</small>
        <input type="file" disabled={busy} accept={k===1?'.csv':'.xlsx'} onChange={e=>{
          const next=files.slice()
          next[k]=e.target.files?.[0]
          setFiles(next);setBills([]);setError('')
        }}/>
      </label>)}</div>
      <button className="btn primary" disabled={busy||(!files[1]&&!files[2])} onClick={run}>{busy?'正在匹配…':'开始分类'}</button>
      <p className="sub">传入 iCost 时优先使用同笔分类，近期同名记录每隔 90 天权重减半；不传 iCost 时仅用关键词规则，建议逐笔核对。只改支付宝「交易分类」和微信「交易类型」，保留原表头和金额。</p>
      {error&&<p role="alert">{error}</p>}
    </section>
    {bills.length>0&&<>
      {mode==='rules'&&<p className="sub">当前为「仅关键词」模式：未使用 iCost 历史账单，分类依据只有关键词规则与餐饮美食兜底，请重点核对「待核对」列后再下载。</p>}
      <div className="bill-summary">{bills.map(b=><section className="card" key={b.platform}>
        <h3>{b.platform} · {b.items.length} 笔</h3>
        <div className="big">{b.items.filter(i=>i.cat&&i.cat!==i.old).length} 笔改写</div>
        <p className="sub">{b.items.filter(i=>i.review).length} 笔待核对，下载包含全部流水</p>
        <button className="btn primary" onClick={()=>download(b)}>下载{b.platform}副本</button>
      </section>)}</div>
      <section className="card">
        <div className="bill-controls">
          {['待核对','全部',...bills.map(b=>b.platform),'保留原值'].map(f=><button key={f} onClick={()=>setFilter(f)} className={'btn '+(f===filter?'primary':'')}>{f}</button>)}
          <input placeholder="搜索商户、商品、金额或分类" value={query} onChange={e=>setQuery(e.target.value)}/>
        </div>
        <p className="sub">显示 {visible.length} 笔。可直接修改分类，或选「保留原值」撤销改写。重新分类会清除手动调整。</p>
        <div className="bill-scroll"><table><thead><tr>{['来源 / 时间','商户及商品','金额（元）','原值','导出分类','依据'].map(t=><th key={t}>{t}</th>)}</tr></thead>
        <tbody>{visible.map(({b,i})=><tr key={b.platform+i.n}>
          <td>{b.platform} 第 {i.n} 行<br/><small>{i.time}</small></td>
          <td>{i.merchant}<div className="sub">{i.product}</div></td>
          <td>{i.dir} {i.amount}</td><td>{i.old}</td>
          <td><select aria-label={b.platform+i.n+'分类'} value={i.cat} onChange={e=>{
            i.cat=e.target.value;i.review=false;i.reason='手动选择';setBills([...bills])
          }}><option value="">保留原值</option>
          {i.cat&&!categories.includes(i.cat)&&<option>{i.cat}</option>}
          {categories.map(c=><option key={c}>{c}</option>)}</select></td>
          <td>{i.reason}{i.review&&<button className="btn" onClick={()=>{i.review=false;setBills([...bills])}}>确认</button>}</td>
        </tr>)}</tbody></table></div>
        {!visible.length&&<p className="muted">{filter==='待核对'&&!query?'没有待核对的交易':'没有符合条件的交易'}</p>}
      </section>
    </>}
  </div>
}
