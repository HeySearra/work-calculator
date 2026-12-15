import {csv,workbook} from './files'
import rules from './rules.json'

export const categories = ('餐饮 三餐 零食 水果 蔬菜 饮料 公共交通 公交车 地铁 打车 快递 自行车 服饰 衣服 饰品 鞋 日用百货 数码 摄影 手机电脑 '+
'住房 房租 维修 水电费 家电家具 家居饰品 政府服务 种花 运动 游泳&潜水&冲浪 健身 跳舞 骑行 攀岩 露营 划船 宠物 岁岁 冬冬 暮暮年年 '+
'娱乐 电影&演出 活动 洗浴按摩 其他兴趣爱好 医疗 门诊/买药 住院 疫苗 体检 保险 保健 汽车 停车 加油 车险 车保养 汽车用品 过路费 买车 充电 罚款 '+
'通讯 网费 话费 应用软件 护肤美妆 护肤品 做项目 美发 美妆 学习 书籍 教育 兴趣爱好 办公 人情 家人 礼金 礼物 捐赠 麻将 旅行 美食 门票 住宿 火车 飞机 大巴 租车 买东西 娱乐项目 保障 金融保险 人身保险 购物 浪费').split(' ')
const norm=(s:string)=>s.toLowerCase().replace(/[\s\p{P}]/gu,'')
const cents=(s:string)=>Math.round(Math.abs(Number(s.replace(/[￥¥,]/g,'')))*100)
const date=(s:string)=>s.trim().replace(/\//g,'-')
const keywords=[['养老金','人身保险'],['宠物','宠物'],['糕点','零食'],...rules].filter(([,c])=>categories.includes(c))

export function history(data:Uint8Array){
  const [head,...rows]=workbook(data).rows
  if(head?.cells.slice(0,5).join()!=='日期,类型,金额,一级分类,二级分类'||head.cells[7]!=='备注') throw Error('请选择 iCost 导出的收支账单')
  return rows.map(({cells:[d,type,a,parent,child,account,,note]})=>{
    const cat=categories.includes(child.trim()) ? child.trim() : parent.trim()
    return {time:date(d),type,amount:cents(a),cat,account,note:norm(note),stamp:Date.parse(date(d).replace(' ','T'))}
  }).filter(h=>Number.isFinite(h.stamp)&&h.cat)
}
type History=ReturnType<typeof history>
export function classify(data:Uint8Array,platform:'支付宝'|'微信',hist:History=[]){
  const ali=platform==='支付宝'
  const source=ali?csv(data):workbook(data)
  const header=source.rows.findIndex(({cells:c})=>c[0]==='交易时间'&&c[1]===(ali?'交易分类':'交易类型')&&c[2]==='交易对方'&&c[ali?6:5]?.startsWith('金额'))
  if(header<0) throw Error('未找到'+platform+'原始表头')
  const index=new Map<string,History>()
  const examples=hist.filter(h=>h.type==='支出'&&categories.includes(h.cat)&&h.note)
  for(const h of hist){
    if(h.account.includes(ali?'微信':'支付宝')) continue
    if(!index.has(h.time)) index.set(h.time,[])
    index.get(h.time)!.push(h)
  }
  const now=Date.now()
  const items=source.rows.slice(header+1).filter(r=>/^\d{4}[-/]/.test(r.cells[0])).map(({n,cells:c})=>{
    const [time,old,merchant]=c, [product,dir,amount,,status]=c.slice(ali?4:3)
    if(!amount||!Number.isFinite(cents(amount))) throw Error(platform+'第 '+n+' 行金额格式异常')
    const text=norm(merchant+' '+product)
    const result=(cat:string,reason:string,review=false)=>({n,time,old,merchant,product,amount,dir,cat,reason,review})
    const type=status.includes('退款成功')?'退款入账':dir
    const candidates=(index.get(date(time))??[]).filter(h=>h.type===type)
    const exact=candidates.filter(h=>h.amount===cents(amount))
    const related=candidates.filter(h=>[merchant,product].some(v=>norm(v).length>=2&&h.note.includes(norm(v))))
    const match=exact.length===1?exact[0]:related.length===1?related[0]:undefined
    if(match&&(categories.includes(match.cat)||type==='收入')){
      return match.amount===cents(amount)?result(match.cat,'iCost 同笔'):result(match.cat,'同秒同商户，iCost 金额 '+(match.amount/100).toFixed(2),true)
    }
    if(candidates.length) return result('','匹配冲突',true)
    if(old==='投资理财'||/蚂蚁财富|零钱通/.test(old+merchant)) return result('','理财保留')
    if(dir!=='支出'&&!status.includes('退款成功')) return result('','未匹配收款或转账')
    const order=text.match(/p\d{15,}/)?.[0]
    if(order){
      const cats=new Set(examples.filter(h=>h.note.includes(order)).map(h=>h.cat))
      if(cats.size===1) return result([...cats][0],'iCost 订单号',true)
    }
    if(text.includes('养老金')) return result('人身保险','养老金保费',true)
    const scores=new Map<string,number>()
    const keys=[product,merchant].map(norm).filter(k=>k.length>=3&&!/拼多多|美团平台商户|小红书|先用后付|付款|收款|订单|转账|淘宝/.test(k))
    if(keys.length) for(const h of examples){
      if(!keys.includes(h.note)) continue
      const weight=2**(-Math.max(0,now-h.stamp)/(90*86400000))
      scores.set(h.cat,(scores.get(h.cat)??0)+weight)
    }
    const best=[...scores].sort((a,b)=>b[1]-a[1])[0]
    if(best&&best[1]>=0.75*[...scores.values()].reduce((a,b)=>a+b,0)) return result(best[0],'近期同名记录',true)
    const rule=keywords.find(([k])=>text.includes(k))
    if(rule) return result(rule[1],'关键词「'+rule[0]+'」',true)
    return result(old==='餐饮美食'?'餐饮':'','需确认',true)
  })
  if(!items.length) throw Error(platform+'账单中未找到交易')
  return {platform,items,save:()=>source.save(new Map(items.filter(i=>i.cat&&i.cat!==i.old).map(i=>[i.n,i.cat])))}
}
export type Bill=ReturnType<typeof classify>
