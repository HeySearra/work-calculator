import {csv,workbook} from './files'

// 与服务端 bill_model.json / bill_rules.json 的分类名保持一致
export const categories = ('餐饮 三餐 零食 水果 蔬菜 饮料 公共交通 公交车 地铁 打车 快递 自行车 服饰 衣服 饰品 鞋 日用百货 数码 摄影 手机电脑 '+
'住房 房租 维修 水电费 家电家具 家居饰品 政府服务 种花 运动 游泳&潜水&冲浪 健身 跳舞 骑行 攀岩 露营 划船 宠物 岁岁 冬冬 暮暮年年 '+
'娱乐 电影&演出 活动 洗浴按摩 其他兴趣爱好 医疗 门诊/买药 住院 疫苗 体检 保险 保健 汽车 停车 加油 车险 车保养 汽车用品 过路费 买车 充电 罚款 '+
'通讯 网费 话费 应用软件 护肤美妆 护肤品 做项目 美发 美妆 学习 书籍 教育 兴趣爱好 办公 人情 家人 礼金 礼物 捐赠 麻将 旅行 美食 门票 住宿 火车 飞机 大巴 租车 买东西 娱乐项目 保障 金融保险 人身保险 购物 浪费').split(' ')

export type Candidate={cat:string,p:number}
export type Item={
  n:number,time:string,old:string,merchant:string,product:string,
  dir:string,amount:string,cat:string,conf:number,reason:string,review:boolean,
  margin:number,candidates:Candidate[]
}
export type Bill={platform:'支付宝'|'微信',items:Item[],save:()=>Uint8Array}

/** 分类决策在服务端完成；这里只把结果接到本地文件改写器上，生成可下载的副本。 */
export function fromServer(data:Uint8Array,platform:'支付宝'|'微信',res:{items:Item[]}):Bill{
  const source=platform==='支付宝'?csv(data):workbook(data)
  return {platform,items:res.items,
    save:()=>source.save(new Map(res.items.filter(i=>i.cat&&i.cat!==i.old).map(i=>[i.n,i.cat])))}
}
