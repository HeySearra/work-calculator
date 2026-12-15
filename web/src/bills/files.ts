import { unzipSync, zipSync, strFromU8, strToU8 } from 'fflate'
import { XMLParser } from 'fast-xml-parser'

export type Row = { n:number, cells:string[] }
export type Changes = Map<number,string>
const list = (x:any):any[] => x == null ? [] : Array.isArray(x) ? x : [x]
const content = (x:any):string => String(x?.t?.['#text'] ?? x?.t ?? list(x?.r).map(content).join(''))

// Read text and identifiers without coercing long transaction numbers to floats.
export function workbook(bytes:Uint8Array) {
  let size = 0
  const zip = unzipSync(bytes,{filter(entry){
    size += entry.originalSize
    if(size > 80_000_000) throw Error('解压后文件超过 80 MB，请缩短账单周期')
    return true
  }})
  const path = 'xl/worksheets/sheet1.xml'
  if(!zip[path]) throw Error('请使用原始 XLSX 导出文件')
  const xml = strFromU8(zip[path])
  const parser = new XMLParser({ignoreAttributes:false,parseTagValue:false,trimValues:false,removeNSPrefix:true})
  const ss = zip['xl/sharedStrings.xml']
  const strings = ss ? list(parser.parse(strFromU8(ss)).sst.si).map(content) : []
  const rows:Row[] = list(parser.parse(xml).worksheet.sheetData.row).map(r=>{
    const cells:string[] = Array(21).fill('')
    for(const c of list(r.c)){
      const ref = c['@_r']
      if(!/^[A-U]\d+$/.test(ref)) continue
      cells[ref.charCodeAt(0)-65] = c['@_t']==='s' ? strings[Number(c.v)] : c.is ? content(c.is) : String(c.v ?? '')
    }
    if(+cells[0]>20000 && +cells[0]<100000){
      cells[0]=new Date(Math.round((+cells[0]-25569)*86400)*1000).toISOString().slice(0,19).replace('T',' ')
    }
    return {n:Number(r['@_r']),cells}
  })
  function save(changes:Changes){
    const pending = new Map(changes)
    const result = xml.replace(/<c\b([^>]*\br="B(\d+)"[^>]*)>(?!<\/c>)[\s\S]*?<\/c>/g,(raw,attrs:string,num:string)=>{
      const cat = pending.get(+num)
      if(!cat) return raw
      if(attrs.endsWith('/')) throw Error('分类单元格为空，请检查原文件')
      pending.delete(+num)
      const text = cat.replace(/&/g,'&amp;').replace(/</g,'&lt;')
      return '<c'+attrs.replace(/\s+t="[^"]*"/,'')+' t="inlineStr"><is><t>'+text+'</t></is></c>'
    })
    if(pending.size) throw Error('微信分类列格式不兼容')
    return zipSync({...zip,[path]:strToU8(result)})
  }
  return {rows,save}
}

// Only replace the original byte span of field B. Preserve mixed newlines and quoting.
export function csv(bytes:Uint8Array){
  let decoder = new TextDecoder('utf-8',{fatal:true})
  try { decoder.decode(bytes) } catch { decoder = new TextDecoder('gb18030') }
  const rows:Row[] = []
  const spans = new Map<number,number[]>()
  let start=0, quoted=false, cells:string[]=[]
  for(let i=0;i<=bytes.length;i++){
    const b=bytes[i]
    if(b===34 && (quoted || i===start)){
      if(quoted && bytes[i+1]===34){ i++; continue }
      quoted=!quoted
    }
    if(quoted || (b!==44 && b!==10 && i!==bytes.length)) continue
    const end=bytes[i-1]===13 ? i-1 : i
    const n=rows.length+1
    if(cells.length===1) spans.set(n,[start,end])
    cells.push(decoder.decode(bytes.subarray(start,end)).replace(/^"|"$/g,'').replace(/""/g,'"'))
    start=i+1
    if(b!==44){ rows.push({n,cells}); cells=[] }
  }
  if(quoted) throw Error('CSV 引号未闭合')
  function save(changes:Changes){
    const gb = new Map<string,number[]>()
    if(decoder.encoding!=='utf-8'){
      for(let a=129;a<=254;a++) for(let b=64;b<=254;b++){
        if(b!==127) gb.set(decoder.decode(Uint8Array.of(a,b)),[a,b])
      }
    }
    const parts:Uint8Array[]=[]
    let pos=0
    for(const [n,[a,b]] of spans){
      const cat=changes.get(n)
      if(!cat) continue
      const encoded=gb.size ? new Uint8Array([...cat].flatMap(c=>gb.get(c)??[c.charCodeAt(0)])) : strToU8(cat)
      if(decoder.decode(encoded)!==cat) throw Error('该分类无法用原编码保存')
      parts.push(bytes.subarray(pos,a),encoded)
      pos=b
    }
    parts.push(bytes.subarray(pos))
    const out=new Uint8Array(parts.reduce((n,p)=>n+p.length,0))
    let offset=0
    for(const part of parts){out.set(part,offset);offset+=part.length}
    return out
  }
  return {rows,save}
}
