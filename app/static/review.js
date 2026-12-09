/* Independent human review; no project writes or prediction hints. */
'use strict';
const $ = id => document.getElementById(id);
let bundle = null, index = 0, loadVersion = 0;
const names = {visible:'可见',absent:'不可见',uncertain:'不确定',ground:'落地',interception:'拦截',out_of_bounds:'出界',possession_change:'球权变化',score:'得分',jump_catch:'跳接',layout:'飞扑'};
const count = () => Math.floor(bundle.media.duration * 2 + 0.5);
const notify = message => { $('status').textContent = message; };
async function request(url) { const r = await fetch(url); if (!r.ok) throw Error('素材读取失败'); return r.json(); }
function validate(b) {
  if (!b || b.schema_version !== 1 || b.annotation_source !== 'human' || b.sample_fps !== 2 || !b.media || b.media.sha256 !== bundle.media.sha256 || !Number.isFinite(b.media.duration) || Math.abs(b.media.duration-bundle.media.duration)>0.05) throw Error('标注格式或素材不匹配');
  for (const key of ['visibility','events','reviewed_ranges']) if (!Array.isArray(b[key])) throw Error('标注列表无效');
  const seen = new Set();
  for (const r of b.visibility) {
    if (!r || !Number.isInteger(r.sample_index) || r.sample_index<0 || r.sample_index>=count() || seen.has(r.sample_index) || !['visible','absent','uncertain'].includes(r.visible)) throw Error('采样标签无效');
    seen.add(r.sample_index);
  }
  for (const r of b.events) if (!r || !Number.isFinite(r.time) || r.time<0 || r.time>bundle.media.duration || !Object.hasOwn(names,r.kind) || ['visible','absent','uncertain'].includes(r.kind) || !['confirmed','uncertain'].includes(r.certainty)) throw Error('事件标注无效');
  const eventKeys = b.events.map(r=>JSON.stringify([r.time,r.kind]));
  if(new Set(eventKeys).size!==eventKeys.length) throw Error('事件标注重复');
  for (const r of b.reviewed_ranges) if (!r || !Number.isFinite(r.start) || !Number.isFinite(r.end) || r.start<0 || r.start>=r.end || r.end>bundle.media.duration) throw Error('审核范围无效');
}
function render() {
  const row = bundle.visibility.find(r=>r.sample_index===index);
  $('frame-status').textContent = `采样 ${index} / ${count()-1} · ${( (index+0.5)/2 ).toFixed(2)} 秒 · ${row?names[row.visible]:'未标注'} · 已标 ${bundle.visibility.length} 个采样`;
  for (const b of $('labels').querySelectorAll('[data-label]')) {b.disabled=$('video').seeking || !$('video').paused || $('video').readyState<2; b.setAttribute('aria-pressed',String(row?.visible===b.dataset.label));}
  $('records').replaceChildren();
  for (const key of ['events','reviewed_ranges']) bundle[key].forEach((r,i)=>{
    const li=document.createElement('li');
    li.textContent=key==='events'?`${r.time.toFixed(2)} 秒 · ${names[r.kind]} · ${r.certainty==='confirmed'?'已确认':'不确定'}`:`已审核 ${r.start.toFixed(2)}–${r.end.toFixed(2)} 秒`;
    const b=document.createElement('button');b.className='button secondary';b.textContent='删除';b.onclick=()=>{bundle[key].splice(i,1);save();};li.append(b);$('records').append(li);
  });
}
function save() { render(); try {localStorage.setItem('panjian-review:'+bundle.media.sha256,JSON.stringify(bundle));notify('已保存到当前浏览器，尚未上传服务器');} catch {notify('浏览器保存失败，请立即下载 JSON 备份');} }
function seek(value) {
  if(!bundle || !Number.isInteger(value)) return;
  index=Math.max(0,Math.min(count()-1,value));$('sample').value=index;
  $('video').pause();$('video').currentTime=(index+0.5)/2;render();
}
$('projects').onchange=async()=>{
  const version=++loadVersion,pid=$('projects').value;bundle=null;$('workspace').hidden=true;$('video').pause();
  if(!pid) return;
  notify('正在核对素材指纹…');
  try {
    const media=await request(`/api/projects/${encodeURIComponent(pid)}/review-media`);
    if(version!==loadVersion) return;
    bundle={schema_version:1,annotation_source:'human',media,sample_fps:2,visibility:[],events:[],reviewed_ranges:[]};
    try {const saved=localStorage.getItem('panjian-review:'+media.sha256);if(saved){const b=JSON.parse(saved);validate(b);bundle=b;}} catch {notify('缓存无效，已载入空白标注');}
    index=0;$('sample').value=0;$('sample').max=count()-1;$('end').value='';
    $('video').src=`/api/projects/${encodeURIComponent(pid)}/source`;$('workspace').hidden=false;render();notify(`已载入 ${media.name} · ${media.duration.toFixed(2)} 秒`);
  } catch(e){notify(e.message);}
};
$('video').addEventListener('loadedmetadata',()=>seek(0));
for(const event of ['seeked','seeking','play','pause','loadeddata']) $('video').addEventListener(event,()=>{if(bundle)render();});
$('prev').onclick=()=>seek(index-1);$('next').onclick=()=>seek(index+1);$('sample').onchange=()=>seek(Number($('sample').value));
for(const b of $('labels').querySelectorAll('[data-label]')) b.onclick=()=>{
  const v=$('video');if(!bundle || v.seeking || !v.paused || Math.abs(v.currentTime-(index+0.5)/2)>0.06){notify('请先用采样导航定位并暂停，再标注');return;}
  bundle.visibility=bundle.visibility.filter(r=>r.sample_index!==index);bundle.visibility.push({sample_index:index,visible:b.dataset.label});save();
};
$('unlabel').onclick=()=>{bundle.visibility=bundle.visibility.filter(r=>r.sample_index!==index);save();};
$('event').onclick=()=>{if(bundle.events.some(e=>e.time===$('video').currentTime && e.kind===$('kind').value)){notify('此事件已记录');return;}bundle.events.push({time:$('video').currentTime,kind:$('kind').value,certainty:$('certainty').value});save();};
$('range').onclick=()=>{const start=Number($('start').value),end=Number($('end').value);if(!$('end').value || !Number.isFinite(start) || !Number.isFinite(end) || start<0 || start>=end || end>bundle.media.duration){notify('请输入有效的已审核起止时间');return;}bundle.reviewed_ranges.push({start,end});save();};
$('download').onclick=()=>{const url=URL.createObjectURL(new Blob([JSON.stringify(bundle,null,2)],{type:'application/json'}));const a=document.createElement('a');a.href=url;a.download=`annotations-${bundle.media.sha256.slice(0,12)}.json`;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);};
$('import').onchange=async()=>{const active=bundle;try {const file=$('import').files[0];if(!file)return;const b=JSON.parse((await file.text()).replace(/^\uFEFF/,''));if(bundle!==active)throw Error('素材已切换，请重新导入');validate(b);bundle=b;save();}catch(e){notify(e.message);}finally{$('import').value='';}};
(async()=>{try {const projects=await request('/api/projects');for(const p of projects){const o=document.createElement('option');o.value=p.id;o.textContent=p.name;$('projects').append(o);}const pid=new URLSearchParams(location.search).get('project');if(projects.some(p=>p.id===pid)){$('projects').value=pid;$('projects').dispatchEvent(new Event('change'));}}catch(e){notify(e.message);}})();
