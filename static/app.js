const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const icon = name => `<svg class="icon" aria-hidden="true"><use href="#icon-${name}"></use></svg>`;
function updateRuntimeBadge(){const el=$('#header-model-state'),r=state.runtime;if(!el||!r)return;const labels={unloaded:'模型待机',waiting_resources:'等待显存',loading:'模型加载中',ready:'模型已就绪',unloading:'释放显存中',external:'外部模型服务'};el.dataset.status=r.status;el.innerHTML=`<i></i><span>${esc(labels[r.status]||'模型状态')}</span>`;el.title=r.message;}
const state = {videos:[], jobs:[], skills:[], bootstrap:null, view:'library', filter:'all', query:'', page:0, video:null, rows:[], rowMap:new Map(), selected:0, dirty:false, run:null, threshold:.8, gap:.2, keepUnknown:true, classes:[], still:true};
const runtimeNames = {unloaded:'未加载 · 不占显存',waiting_resources:'等待显存',loading:'正在加载',ready:'已就绪',unloading:'正在释放',external:'外部服务'};
const stageNames = {waiting_slot:'等待执行名额',waiting_resources:'等待显存',loading_model:'加载模型',analyzing:'分析中',correcting_output:'校验并重试'};
const tabId = Array.from(crypto.getRandomValues(new Uint8Array(16)),x=>x.toString(16).padStart(2,'0')).join('');
let presenceActive=false;
async function heartbeat(active=true){if(!presenceActive)return;try{const r=await fetch('/api/presence',{method:'POST',headers:{'X-Studio-Request':'1','Content-Type':'application/json'},body:JSON.stringify({tab_id:tabId,active}),keepalive:!active});if(r.status===401)presenceActive=false}catch{}}
function runtimePanel(){
  const r=state.runtime;if(!r?.managed)return '';
  const ready=r.status==='ready', idle=r.status==='unloaded';
  const label=ready?'推理服务可用':runtimeNames[r.status]||r.status;
  const limit=Math.min(r.max_instances||1,r.max_concurrent_jobs||4), busy=r.active_instances||0;
  const instances=(r.instances||[]).map(s=>`<span class="instance-chip">GPU ${esc(s.gpus.join(' + '))} · ${s.job_id?(s.status==='ready'?'分析中':'加载中'):'空闲'}</span>`).join('');
  return `<div class="runtime-strip" data-status="${esc(r.status)}"><div class="runtime-symbol">${icon('layers')}</div><div class="runtime-copy"><div><strong>${esc(r.model||'本地视觉模型')}</strong><span class="runtime-indicator">${esc(label)}</span></div><p>并行 ${busy} / ${limit}<span>·</span>按显存分配 · 支持同卡并行<span>·</span>空闲 ${Math.round(r.idle_seconds/60)} 分钟后释放</p>${instances?'<div class="runtime-instances">'+instances+'</div>':''}</div><button class="runtime-settings" data-view="settings">服务设置 ${icon('arrow')}</button></div>`;
}
const statusNames = {queued:'等待中',running:'分析中',cancelling:'正在停止',cancelled:'已停止',completed:'已完成',failed:'失败',interrupted:'已中断'};
const kindNames = {human:'人工复核',model_observed:'AI 实际分析帧',v4_observed:'v4 观测锚点',v4_inferred:'v4 推断帧'};
const isDtq = () => state.video?.meta.taxonomy === 'dtq-v1';
const currentClasses = () => isDtq() ? state.bootstrap.dtq_classes : state.bootstrap.classes;
const ignoredFrame = row => isDtq() && row?.status === 'confirmed' && row.scores.unclear_visibility >= .5;
const zeroScores = () => Object.fromEntries(Object.keys(currentClasses()).map(k=>[k,0]));
function toast(message,error=false){const el=$('#toast');el.textContent=message;el.classList.toggle('error',error);el.classList.remove('hidden');clearTimeout(toast.timer);toast.timer=setTimeout(()=>el.classList.add('hidden'),6000)}
async function api(path,options={}){const r=await fetch(path,{...options,headers:{'X-Studio-Request':'1',...(options.body && typeof options.body==='string'?{'Content-Type':'application/json'}:{}),...options.headers}});if(!r.ok){let body;try{body=await r.json()}catch{body={detail:'请求失败'}}if(r.status===401){$('#login').classList.remove('hidden');$('#shell').classList.add('hidden')}throw Error(typeof body.detail==='string'?body.detail:'参数不符合要求，请检查输入')}return r.json()}
const handle = fn => async (...args) => {try{await fn(...args)}catch(e){toast(e.message,true)}};
const time = t => `${Math.floor(t/60).toString().padStart(2,'0')}:${Math.floor(t%60).toString().padStart(2,'0')}`;
const precise = seconds => {
  const ms = Math.round(seconds * 1000);
  return time(ms / 1000) + '.' + String(ms % 1000).padStart(3, '0');
};
const pct = n => (100*n).toFixed(1)+'%';
const count = n => Number(n).toLocaleString('zh-CN');
const titleMap={statistics:'数据统计',library:'训练视频库',production:'生产视频库',review:'标注工作台',jobs:'任务队列',skills:'病害 Skills',settings:'服务设置'};
function dirtyGuard(){return !state.dirty || window.confirm('当前帧有未保存的修改。确认放弃这些修改？')}
async function load(){[state.bootstrap,state.videos,state.jobs,state.skills,state.runtime]=await Promise.all([api('/api/bootstrap'),api('/api/videos'),api('/api/jobs'),api('/api/skills?taxonomy=dtq-v1'),api('/api/model-runtime')]);updateRuntimeBadge();$('#nav-count').textContent=state.videos.length;$('#mode-label').innerHTML=state.bootstrap.local_preview?'本地预览<small>仅通过本机或安全转发访问</small>':state.bootstrap.access_mode==='intranet'?'内网工作室<small>已启用团队登录</small>':'团队工作室<small>已启用登录保护</small>';$('#logout').classList.toggle('hidden',state.bootstrap.local_preview);$('#queue-dot').classList.toggle('live',state.jobs.some(j=>['queued','running'].includes(j.status)))}
function head(title,desc,action=''){return `<div class="page-head"><div><h1>${esc(title)}</h1><p>${esc(desc)}</p></div>${action}</div>`}
async function navigate(view,id){if($('.desk')?.inert || !dirtyGuard())return;rememberPosition();state.dirty=false;stopFramePlayback();$('#player')?.pause();state.view=view;document.body.dataset.currentView=view;$$('[data-view]').forEach(x=>x.classList.toggle('active',x.dataset.view===view));$('#breadcrumb').textContent=titleMap[view];if(view==='review'){if(id)await openVideo(id);else if(state.video)await openVideo(state.video.id);else $('#content').innerHTML=head('标注工作台','从视频库选择一段视频，开始逐帧复核。')+'<div class="empty"><h2>还没有打开视频</h2><a href="#library">前往视频库</a></div>'}else if(view==='library'||view==='production'){
  clearTimeout(renderLibrary.timer);
  state.page=0;
  state.filter='all';
  state.query='';
  selectedVideos.clear();
  removedView=false;
  if (await fetchLibrary() && state.view===view) renderLibrary();
}else if(view==='statistics')renderStatistics();else if(view==='jobs')renderJobs();else if(view==='skills'){
  state.skills=await api('/api/skills?taxonomy=dtq-v1');
  if (state.view===view) renderSkills();
}else renderSettings();if(state.view!==view)return;location.hash=view+(view==='review'&&state.video?'/'+state.video.id:'');}
function sourceLabel(video) {
  return {
    fhwa: 'FHWA · InfoPave',
    pothole_v2: 'Pothole Videos · v2',
    v4: 'RoadSens · v4 副本'
  }[video.source] || '自主上传';
}

const selectedVideos = new Set();
let librarySort = 'created';
let descending = true;
let removedView = false;
let libraryRequest = 0;
const qualityNames = {
  queued:'等待处理', running:'去隔行中', ready:'已去隔行',
  original:'已切回原片', skipped:'保留原画', failed:'处理失败 · 可重试'
};
function previewQuery(video) {
  const enhanced = video.previewEnhanced ?? ((video.meta || video).quality === 'ready');
  return enhanced ? '?enhanced=true' : '';
}
async function fetchLibrary() {
  const request = ++libraryRequest;
  const videos = await api('/api/videos?removed=' + removedView);
  if (request !== libraryRequest) return false;
  state.videos = videos;
  return true;
}
function batchToolbar(rows) {
  const options = {created:'入库时间',name:'视频名称',duration:'时长',frame_count:'帧数',reviewed:'已确认帧数',progress:'确认进度',quality:'处理状态'};
  return `<div class="batch-tools">
    <label><input type="checkbox" id="all-results" ${rows.length?'':'disabled'}>全选匹配结果（${rows.length}）</label>
    <span id="chosen-count"></span>
    ${removedView ? '<button data-batch="restore">恢复入库</button>' :
      '<button data-batch="annotate" class="batch-ai">AI 初标</button><button data-batch="process">画质处理</button><button data-batch="original">切回原片</button><button data-batch="remove">移出库</button>'}
    <div class="library-order">
      <select id="order-by" aria-label="排序依据">${Object.entries(options).map(([key,label])=>
        `<option value="${key}" ${librarySort===key?'selected':''}>按${label}</option>`).join('')}</select>
      <button id="order-direction">${descending?'降序':'升序'}</button>
    </div>
  </div>`;
}
function compareVideos(a,b) {
  const value = video => librarySort==='progress' ? video.reviewed / (video.frame_count || 1) : video[librarySort] ?? '';
  const x=value(a), y=value(b);
  const order = typeof x==='number' ? x-y : String(x).localeCompare(String(y),'zh-CN',{numeric:true});
  return (descending ? -order : order) || a.id.localeCompare(b.id);
}
function bindBatch(rows, library) {
  const all = $('#all-results');
  const boxes = $$('[data-pick]');
  const eligible = (video, action) => {
    if (action==='original') return video.quality==='ready';
    if (action==='process') return !['queued','running','ready','skipped'].includes(video.quality);
    return true;
  };
  const chosen = action => rows.filter(v=>selectedVideos.has(v.id) && eligible(v,action));
  function sync() {
    const n=chosen('').length;
    all.checked=n>0 && n===rows.length;
    all.indeterminate=n>0 && n<rows.length;
    $('#chosen-count').textContent='已选 '+n;
    boxes.forEach(box=>box.checked=selectedVideos.has(box.dataset.pick));
    $$('[data-batch]').forEach(button=>button.disabled=!chosen(button.dataset.batch).length);
  }
  all.onchange=()=>{
    selectedVideos.clear();
    if (all.checked) rows.forEach(v=>selectedVideos.add(v.id));
    sync();
  };
  boxes.forEach(box=>box.onchange=()=>{
    if(box.checked) selectedVideos.add(box.dataset.pick);
    else selectedVideos.delete(box.dataset.pick);
    sync();
  });
  $('#order-by').onchange=e=>{
    librarySort=e.target.value;
    descending=librarySort!=='name';
    state.page=0;
    renderLibrary();
  };
  $('#order-direction').onclick=()=>{descending=!descending; state.page=0; renderLibrary()};
  $('#removed-view').onclick=handle(async()=>{
    clearTimeout(renderLibrary.timer);
    removedView=!removedView;
    selectedVideos.clear();
    state.page=0;
    state.query='';
    state.filter='all';
    if(await fetchLibrary()) renderLibrary();
  });
  $$('[data-batch]').forEach(button=>button.onclick=handle(async()=>{
    const action=button.dataset.batch;
    const ids=chosen(action).map(v=>v.id);
    if (action==='annotate') {
      if (!ids.length) return;
      button.disabled = true;
      try { await openJob({library,ids}); }
      finally { if (button.isConnected) sync(); }
      return;
    }
    const prompts={
      process:'检测隔行扫描并为符合条件的视频生成去隔行复核副本，其他视频保留原画。原片和标注将保留。',
      remove:'移出后可在本库的「已出库」中恢复，原片和标注将保留。',
      restore:'视频将回到原视频库。',original:'复核页面将使用原片，处理副本保留。'
    };
    if(!ids.length || !confirm(button.textContent+' · '+ids.length+' 部视频\n'+prompts[action])) return;
    button.disabled=true;
    try {
      const result=await api('/api/library/batch',{method:'POST',body:JSON.stringify({action,library,ids})});
      toast((action==='process'?'已提交画质处理':'操作完成')+' · '+result.changed+' 部');
      selectedVideos.clear();
      if(await fetchLibrary()) renderLibrary();
    } finally { if(button.isConnected) sync() }
  }));
  sync();
}
async function refreshQuality() {
  if(!['production','library'].includes(state.view) || document.hidden || removedView) return;
  const pending=state.videos.filter(v=>['queued','running'].includes(v.quality));
  if(!pending.length || $('#video-search')===document.activeElement) return;
  const view=state.view;
  if(await fetchLibrary() && view===state.view) {
    const statuses=new Map(state.videos.map(v=>[v.id,v.quality]));
    if(pending.some(v=>statuses.get(v.id)!==v.quality)) renderLibrary();
  }
}
setInterval(handle(refreshQuality),5000);
function renderLibrary(){
  if (!['library','production'].includes(state.view)) return;
  const production = state.view === 'production';
  const library = production ? 'production' : 'training';
  const videos = state.videos.filter(video => video.library === library);
  const ready = video => video.annotated > 0 || (production && video.cut_count != null);
  const n=videos.length, duration=videos.reduce((s,v)=>s+v.duration,0),observed=videos.reduce((s,v)=>s+v.annotated,0),reviewed=videos.reduce((s,v)=>s+v.reviewed,0);let rows=videos.filter(v=>(state.filter==='all'||(state.filter==='ready'?ready(v):!ready(v)))&&v.name.toLowerCase().includes(state.query.toLowerCase()));
  rows.sort(compareVideos);
  const pages=Math.ceil(rows.length/12);state.page=Math.min(state.page,Math.max(0,pages-1));const shown=rows.slice(state.page*12,state.page*12+12);
  const actions = `<div class="library-actions">
    <button id="removed-view">${icon('archive')} ${removedView?'返回视频库':'已出库'}</button>
    <button class="primary" id="open-upload" ${removedView?'hidden':''}>${icon('upload')} 上传视频</button>
  </div>`;
  const summary = `<div class="library-summary">
    <span>${icon('video')} <b>${count(n)}</b> 部视频</span>
    <span>${icon('clock')} <b>${(duration/60).toFixed(1)}</b> 分钟</span>
    <span>${icon('layers')} 已标注 <b>${count(observed)}</b> 帧</span>
    <span>${icon('check')} 已确认 <b>${count(reviewed)}</b> 帧</span>
  </div>`;
  $('#content').innerHTML = `<div class="page-head library-head">
    <div><h1>${titleMap[state.view]}${removedView?' · 已出库':''}</h1>${summary}</div>${actions}
  </div><div class="toolbar"><div class="tabs"><button data-filter="all" class="${state.filter==='all'?'active':''}">全部视频 ${n}</button><button data-filter="ready" class="${state.filter==='ready'?'active':''}">待复核</button><button data-filter="new" class="${state.filter==='new'?'active':''}">待初标</button></div><label class="search-box">${icon('search')}<input class="search" id="video-search"  aria-label="搜索视频" placeholder="搜索视频名称…" value="${esc(state.query)}"></label></div>${batchToolbar(rows)}<div class="video-grid">${shown.map(v=>`<div class="pick-card">
<label class="pick-box"><input type="checkbox" data-pick="${esc(v.id)}" aria-label="选择 ${esc(v.name)}"></label>
<button ${removedView?'disabled':''} class="video-card" data-video="${esc(v.id)}"><div class="thumbnail"><img src="/api/videos/${encodeURIComponent(v.id)}/frames/0${previewQuery(v)}" loading="lazy" alt="${esc(v.name)}的首帧"><span class="pill ${ready(v)?'':'amber'}">${production && v.cut_count != null ? 'DTQ · '+v.cut_count+' 段' : ready(v)?'可复核':'待初标'}</span>${v.quality?`<span class="quality-label" data-quality="${esc(v.quality)}">${esc(qualityNames[v.quality])}</span>`:''}<span class="duration">${time(v.duration)}</span></div><div class="card-body"><h3>${esc(v.name)}</h3><div class="card-meta"><span>${sourceLabel(v)}</span><span>·</span><span>${count(v.frame_count)} 帧</span></div><div class="card-bottom"><span>已确认 ${count(v.reviewed)} / ${count(v.frame_count)} 帧</span><span class="arrow">${reviewAction(v)} ${icon('arrow')}</span></div><div class="review-progress" aria-hidden="true"><span style="width:${Math.min(100,100*v.reviewed/(v.frame_count||1))}%"></span></div></div></button></div>`).join('')}</div>${!rows.length?`<div class="empty"><h2>${removedView?"暂无匹配的出库视频":n?"没有匹配的视频":production?"上传待生产的视频":"上传训练视频"}</h2><p>${n?"请调整搜索或筛选条件":removedView?"已出库的视频可在此恢复":"点击上传视频开始标注"}</p></div>`:''}<div class="pager"><span>共 ${rows.length} 段视频${rows.length?' · 第 '+(state.page+1)+' / '+pages+' 页':''}</span><div><button id="prev-page" ${!state.page?'disabled':''}>← 上一页</button><button id="next-page" ${state.page+1>=pages?'disabled':''}>下一页 →</button></div></div>`;
  const batchIcons = {annotate:'scan', process:'skills', original:'photo', remove:'archive', restore:'undo'};
  $$('[data-batch]').forEach(button => button.insertAdjacentHTML('afterbegin', icon(batchIcons[button.dataset.batch])));
  $('#order-direction').insertAdjacentHTML('afterbegin', icon('sort'));
  bindBatch(rows,library);
$('#open-upload').onclick=()=>{
  $('#upload-dialog h2').textContent='上传到'+titleMap[state.view];
  $('#upload-form').dataset.library=library;
  $('#upload-dialog').showModal();
};$$('[data-video]').forEach(b=>b.onclick=handle(() => {
  setReviewOrder(rows);
  return navigate('review', b.dataset.video);
}));$$('[data-filter]').forEach(b=>b.onclick=()=>{selectedVideos.clear();state.filter=b.dataset.filter;state.page=0;renderLibrary()});$('#video-search').oninput=e=>{selectedVideos.clear();state.query=e.target.value;state.page=0;clearTimeout(renderLibrary.timer);renderLibrary.timer=setTimeout(()=>{if(!$('#video-search'))return;const pos=$('#video-search').selectionStart;renderLibrary();$('#video-search').focus();$('#video-search').setSelectionRange(pos,pos)},250)};$('#prev-page').onclick=()=>{state.page--;renderLibrary()};$('#next-page').onclick=()=>{state.page++;renderLibrary()};}
function positionKey(id) {
  return 'roadlabel:position:v1:' + id;
}

function readPosition(video) {
  try {
    const saved = JSON.parse(localStorage.getItem(positionKey(video.id)));
    const size = (video.meta || video).frame_count;
    if (saved?.size === size && Number.isInteger(saved.frame) && saved.frame >= 0 && saved.frame < size) {
      return saved;
    }
  } catch {
    // Storage can be disabled or contain an invalid record.
  }
  return null;
}

function reviewAction(video) {
  const position = readPosition(video);
  return position?.frame ? '继续 #'+position.frame : '打开复核';
}

function rememberPosition() {
  const player = $('#player');
  if (state.view !== 'review' || !player || player.dataset.clip !== state.video?.id) return;
  const frame = playbackIndex();
  const mode = $('#play-mode').value;
  const size = state.video.meta.frame_count;
  const record = JSON.stringify({frame, mode, size});
  if (record === player.dataset.position) return;
  try {
    localStorage.setItem(positionKey(state.video.id), record);
    player.dataset.position = record;
  } catch {
    if (!player.dataset.warned) toast('浏览器无法保存复核位置，请允许本地存储。', true);
    player.dataset.warned = '1';
  }
}

window.addEventListener('pagehide', rememberPosition);
document.addEventListener('visibilitychange', () => {
  if (document.hidden) rememberPosition();
});

let reviewOrder = [];
const orderKey = 'roadlabel:review-order';

function setReviewOrder(rows) {
  reviewOrder = rows.map(row => row.id);
  try {
    sessionStorage.setItem(orderKey, JSON.stringify(reviewOrder));
  } catch {
    // Keep the current tab's order in memory when storage is unavailable.
  }
}

function reviewList(video, videos) {
  const library = videos.filter(item => item.library === video.library);
  const byId = new Map(library.map(item => [item.id, item]));
  if (!reviewOrder.length) {
    try {
      const saved = JSON.parse(sessionStorage.getItem(orderKey));
      if (Array.isArray(saved)) reviewOrder = saved;
    } catch {
      // A fresh tab can always use the library order.
    }
  }
  if (!reviewOrder.includes(video.id)) setReviewOrder(library.sort(compareVideos));
  return reviewOrder.map(id => byId.get(id)).filter(Boolean);
}

function reviewTarget(rows, index, action) {
  if (index < 0) return;
  if (action === 'previous') return rows[index - 1];
  if (action === 'next') return rows[index + 1];
  for (let offset = 1; offset < rows.length; offset++) {
    const row = rows[(index + offset) % rows.length];
    if (row.reviewed < row.frame_count) return row;
  }
}

function updateReviewNav(rows) {
  const nav = $('#review-nav');
  const index = rows.findIndex(row => row.id === state.video.id);
  nav.hidden = index < 0 || state.video.library === 'archive';
  nav.querySelector('output').textContent = (index + 1) + ' / ' + rows.length;
  nav.querySelector('[data-step="previous"]').disabled = index <= 0;
  nav.querySelector('[data-step="next"]').disabled = index >= rows.length - 1;
  nav.querySelector('[data-step="unfinished"]').disabled = rows.length < 2;
}

async function switchReview(action) {
  const desk = $('.desk');
  if (desk.inert || $('#shell').inert) return;
  if (!state.still) selectFrame(playbackIndex(), true);
  desk.inert = true;
  desk.setAttribute('aria-busy','true');
  try {
    const library = state.video.library;
    const videos = await api('/api/videos?library='+encodeURIComponent(library));
    if (!desk.isConnected || state.view !== 'review') return;
    const rows = reviewList(state.video, videos);
    updateReviewNav(rows);
    const index = rows.findIndex(row => row.id === state.video.id);
    const target = reviewTarget(rows, index, action);
    if (!target) {
      toast(index < 0 ? '当前视频已移出本库，请返回视频库。' :
        action === 'unfinished' ? '当前列表中其余视频均已复核完成。' : '已到列表边界。');
      return;
    }
    if (!dirtyGuard()) return;
    rememberPosition();
    await openVideo(target.id, videos);
    if (state.view === 'review' && state.video.id === target.id) {
      location.hash = 'review/'+target.id;
    }
  } finally {
    desk.inert = false;
    desk.removeAttribute('aria-busy');
  }
}

let reviewRequest = 0;
async function openVideo(id, videos = state.videos){
  const request = ++reviewRequest;
  const [video, versions] = await Promise.all([
    api('/api/videos/'+encodeURIComponent(id)), api('/api/jobs?video_id='+encodeURIComponent(id))
  ]);
  if (request !== reviewRequest || state.view !== 'review') return;
  const timeline = await fetchRows(video.id, video.active_run);
  if (request !== reviewRequest || state.view !== 'review') return;
  if (videos !== state.videos && !videos.some(item => item.id === id && item.library === video.library)) {
    throw Error('视频已移库，请刷新列表');
  }
  state.video = video;
  state.reviewList = reviewList(video, videos);
  state.versions = versions;
  state.classes = Object.keys(currentClasses()).slice(0, isDtq() ? 7 : 4);
  state.run = video.active_run;
  state.selected = readPosition(video)?.frame ?? 0;
  applyRows(timeline);
  renderReview();
}
function fetchRows(id, run) {
  const path = '/api/videos/'+encodeURIComponent(id)+'/timeline';
  return api(path+(run?'?run_id='+encodeURIComponent(run):''));
}
async function loadRows(){
  applyRows(await fetchRows(state.video.id, state.run));
}
function applyRows({rows,...info}) {
  state.timeline=info;
  state.rows=rows;
  state.rowMap=new Map(rows.map(row=>[row.frame_index,row]));
  state.coverage = checkCoverage(state.video.meta.frame_count, state.rowMap);
  state.firstGap = state.coverage.firstGap;
}
function nearIndex(t){const pts=state.video.meta.pts;let lo=0,hi=pts.length-1;while(lo<hi){const mid=Math.floor((lo+hi+1)/2);if(pts[mid]<=t)lo=mid;else hi=mid-1}return lo;}
function renderReview() {
  const v = state.video, m = v.meta;
  const production = v.library === 'production';
  const versions = state.versions;
  $('#content').innerHTML = `
  <div class="desk">
    <header class="desk-head">
      <div class="clip-title"><h1>${esc(v.name)}</h1>
        <span>${v.library === 'archive' ? '历史归档' : production ? '生产库' : '训练库'} · ${sourceLabel(m)} · ${time(m.duration)} · ${count(m.frame_count)} 帧 · ${m.fps.toFixed(2)} FPS</span>
      </div>
      <div id="review-nav" role="group" aria-label="连续复核">
        <button data-step="previous" aria-label="上一部" title="上一部">${icon('arrow')}<span>上一部</span></button>
        <output aria-label="当前视频序号"></output>
        <button data-step="next" aria-label="下一部" title="下一部"><span>下一部</span>${icon('arrow')}</button>
        <button data-step="unfinished" title="跳过已完成的视频，到末尾后从头查找">下一部未完成</button>
      </div>
      <select id="version-select" aria-label="标注版本">${versions.length?versions.map(j=>`<option value="${j.id}" ${j.id===state.run?'selected':''}>${j.config.provider==='import'?'v4 导入副本':j.config.provider+' · '+j.id.slice(0,6)} · ${statusNames[j.status]||j.status}</option>`).join(''):'<option value="">尚无 AI 标注</option>'}</select>
      <button id="new-job" class="primary">${icon('scan')} AI 初标</button>
      <details class="exports"><summary>${icon('download')} 导出</summary>
        <div>${production ? '<button id="deliver-json">已确认帧 JSON</button><button id="deliver-csv">已确认帧 CSV</button>' : ''}<button id="export-json">完整记录 JSON</button><button id="export-csv">导出 CSV</button></div>
      </details>
    </header>
    <div class="editing">
      <section class="monitor">
        <div class="video-stage">
          <video id="player" playsinline preload="metadata" src="/api/videos/${encodeURIComponent(v.id)}/media${previewQuery(v)}"></video>
          <img id="still-frame" alt="当前原始帧">
          <span class="stage-badge" id="stage-badge"></span>
          ${['ready','original'].includes(m.quality) ? `
            <div id="source-switch" role="group" aria-label="画面对照">
              <button data-enhanced="false" aria-pressed="${!previewQuery(v)}">原片</button>
              <button data-enhanced="true" aria-pressed="${!!previewQuery(v)}" title="去隔行处理版">处理版</button>
            </div>` : ''}
        </div>
        <div class="transport">
          <div class="time-readout"><strong id="timecode"></strong><span> / ${time(m.duration)}</span></div>
          <div class="shuttle">
            <button id="prev-frame" title="上一帧（←）" aria-label="上一帧">${icon('step')}<span>上一帧</span></button>
            <button id="toggle-video" aria-label="播放">${icon('play')}</button>
            <button id="next-frame" title="下一帧（→）" aria-label="下一帧"><span>下一帧</span>${icon('step')}</button>
          </div>
          <div class="play-options">
            <select id="play-mode" aria-label="播放模式" title="正常播放或逐帧自动前进">
              <option value="0">正常播放</option>
              <option value="1">逐帧 · 1 帧/秒</option>
              <option value="2">逐帧 · 2 帧/秒</option>
              <option value="5">逐帧 · 5 帧/秒</option>
            </select>
            <label>帧号 <input type="number" id="frame-number" min="0" max="${m.frame_count-1}" value="0" aria-label="原始帧号"></label>
          </div>
        </div>
        <div class="range-tools">
          <button id="mark-in" title="将当前帧设为起点（I）">设起点 <kbd>I</kbd></button>
          <button id="mark-out" title="将当前帧设为终点（O）">设终点 <kbd>O</kbd></button>
          <output id="range-description">含首尾帧</output>
          <button id="clear-range" disabled>清除选区</button>
          <button id="first-gap" title="从第 0 帧开始查找缺少标注的原始帧（U）">首个未标注帧 <kbd>U</kbd></button>
        </div>
        <div class="edit-tools">
          <button id="undo-edit" title="撤销最近一次标注 Ctrl+Z">撤销</button>
          <button id="redo-edit" title="重做 Ctrl+Y">重做</button>
          <button id="pick-edit" title="选中播放头下的人工标注">选中当前段</button>
          <button id="split-edit" title="当前帧作为右段首帧">在此拆分</button>
          <button id="merge-edit" title="与右侧相邻且标注相同的区间合并">向右合并</button>
          <button id="coverage-open">完整性检查</button>
          <button id="resize-edit" class="primary" hidden>保存边界</button>
        </div>
        <div class="tracks">
          <div class="scale" id="ruler"></div>
          <div class="track"><span>病害</span><canvas id="anomaly-timeline" height="40"></canvas></div>
          <div class="track"><span>人工</span><div id="manual-track"></div></div>
          <div class="track"><span>路段</span><canvas id="road-timeline" height="22"></canvas></div>
          <div id="dtq-track" class="track" hidden></div>
          <div id="selection-band" hidden>
            <button data-edge="start" title="拖动起点" aria-label="拖动起点"></button>
            <button data-edge="end" title="拖动终点" aria-label="拖动终点"></button>
          </div><div id="needle"></div>
        </div>
        <div class="track-key"><span>达到阈值</span><span>低于阈值</span><span>未知</span>${isDtq()?'<span class="ignore-key">难判已核</span>':''}
          <button id="show-anchors">观测帧 <b id="anchor-count"></b></button>
        </div>
        <div id="anchor-strip" class="observation-strip hidden"></div>
        <section id="cascade-cuts" class="cuts" hidden></section>
        <section class="cuts" ${production ? 'hidden' : ''}>
          <div class="cut-head"><strong>${icon('cut')} 候选区间</strong><span id="keep-text"></span><b id="keep-ratio"></b>
            <button id="filter-button" aria-expanded="false">${icon('skills')} 筛选</button>
          </div>
          <div id="filters" class="hidden"><div class="filter-grid"><label>置信度阈值 <b id="threshold-text">${state.threshold.toFixed(2)}</b><input id="threshold" type="range" min=".01" max="1" step=".01" value="${state.threshold}"></label><label>连接间隔（秒）<input id="gap" type="number" min="0" max="10" step=".1" value="${state.gap}"></label></div><div class="check-grid">${Object.entries(currentClasses()).slice(0,7).map(([k,n])=>`<label><input type="checkbox" data-class="${k}" ${state.classes.includes(k)?'checked':''}>${esc(n)}</label>`).join('')}<label><input type="checkbox" id="keep-unknown" ${state.keepUnknown?'checked':''}>${isDtq()?'保留未判定帧':'保留未知／看不清'}</label></div><p class="hint">筛选用于候选预览和导出。保留未知时，未分析帧也计入候选。</p></div>
          <div id="cut-list"></div>
        </section>
      </section>
      <aside class="inspector">
        <div class="inspect-head"><h3>${isDtq() ? 'DTQ 七类 · 帧标注' : '历史规范 · 帧标注'}</h3><span id="save-state" class="pill amber">待复核</span></div>
        <div class="fields"><p id="source-label" class="hint"></p>${isDtq() ? `<div class="quick-labels">
          <button data-quick="normal">${icon('check')} 填为正常</button>
          <button data-quick="unclear_visibility" title="难判计入复核，训练与交付时忽略">${icon('eyeoff')} 填为难判</button>
        </div>` : ''}<p class="hint">各类独立评分 · 0 至 1</p><div id="scores"></div><label style="margin-top:12px">复核备注<textarea id="review-note" placeholder="记录可见依据、疑点或修正原因…"></textarea></label><details class="origin-note"><summary>查看 AI／导入原始判断</summary><div id="original-note"></div></details></div><div class="review-actions">
          <button id="apply-range" class="wide" hidden>${icon('cut')} 确认选区</button>
          <button id="confirm-frame" class="primary wide">${icon('check')} 确认此帧</button>
          <button id="save-frame">${icon('save')} 存为待核</button>
          <button id="reject-frame" class="reject">${icon('banish')} 排除初标</button>
          <button id="next-pending" class="wide">下一待核帧 ${icon('step')}</button>
        </div>
      </aside>
    </div>
  </div>`;
  $$('[data-quick]').forEach(button => {
    button.onclick = () => {
      for (const field of $$('[data-score]')) {
        field.value = field.dataset.score === button.dataset.quick ? '1' : '0';
        field.previousElementSibling.value = field.value;
      }
      state.dirty = true;
      $('#save-state').textContent = '未保存';
      $('#save-state').className = 'pill amber';
    };
  });
  const toolIcons = {
    'undo-edit':'undo', 'redo-edit':'undo', 'pick-edit':'cut', 'split-edit':'split',
    'merge-edit':'merge', 'mark-in':'bound', 'mark-out':'bound'
  };
  for (const [id, name] of Object.entries(toolIcons)) {
    document.getElementById(id).insertAdjacentHTML('afterbegin', icon(name));
  }
  bindTransport(m);
  bindRange();
  updateReviewNav(state.reviewList);
  $$('#review-nav button').forEach(button => {
    button.onclick = handle(() => switchReview(button.dataset.step));
  });
  $('#new-job').onclick=handle(production ? startCascade : () => openJob());
  const move = document.createElement('button');
  move.id = 'move-library';
  move.textContent = production ? '移至训练库' : '移至生产库';
  if (!['pothole_v2','fhwa','v4'].includes(m.source)) $('.exports div').append(move);
  if (v.library === 'archive') $('#new-job').hidden = true;
  if (production) {
    $('#deliver-json').onclick=()=>exportFile('json',true);
    $('#deliver-csv').onclick=()=>exportFile('csv',true);
  }
  move.onclick = handle(async () => {
    if (!dirtyGuard() || !confirm(move.textContent+'？原片、历史版本和人工标注随视频一起移动。')) return;
    const library = production ? 'training' : 'production';
    await api('/api/videos/'+encodeURIComponent(v.id)+'/library?library='+library, {method:'PUT'});
    state.dirty=false;
    setReviewOrder([]);
    await openVideo(v.id, await api('/api/videos?library='+library));
    toast('已移至'+(production?'训练库':'生产库'));
  });
  $('#export-json').onclick=()=>exportFile('json');$('#export-csv').onclick=()=>exportFile('csv');
  $('#version-select').onchange=handle(async e=>{if(!state.still)selectFrame(playbackIndex(),true);if(!dirtyGuard()){e.target.value=state.run;return}state.range={};state.run=e.target.value;await loadRows();state.dirty=false;selectFrame(state.selected,true);renderTimeline()});['threshold','gap','keep-unknown'].forEach(id=>$('#'+id).oninput=filtersChanged);$$('[data-class]').forEach(x=>x.onchange=filtersChanged);$('#confirm-frame').onclick=handle(()=>saveFrame('confirmed'));$('#save-frame').onclick=handle(()=>saveFrame('pending'));$('#reject-frame').onclick=handle(()=>saveFrame('rejected'));$('#next-pending').onclick=()=>{const next=anchors().find(r=>r.frame_index>state.selected&&r.status==='pending')||anchors().find(r=>r.status==='pending');if(next)selectFrame(next.frame_index);else toast('当前没有待复核的观测锚点')};selectFrame(state.selected,true);renderTimeline();}
let statisticsLibrary = 'training';

async function renderStatistics() {
  const library = statisticsLibrary;
  const controls = Object.entries({training:'训练库', production:'生产库'}).map(([key,label]) =>
    `<button data-stats="${key}" aria-pressed="${library===key}">${label}</button>`).join('');
  $('#content').innerHTML = head('数据统计','按在库视频的当前标注版本统计，人工修改优先。',
    `<div class="stat-actions">${controls}<button id="stat-refresh">刷新</button></div>`) +
    '<div id="stat-results" aria-live="polite">正在统计原片帧…</div>';
  $$('[data-stats]').forEach(button => button.onclick = () => {
    statisticsLibrary = button.dataset.stats;
    renderStatistics();
  });
  $('#stat-refresh').onclick = () => renderStatistics();
  const results = $('#stat-results');
  try {
    const data = await api('/api/statistics?library='+library);
    if (results.isConnected) results.innerHTML = statisticsCharts(data);
  } catch (error) {
    results.textContent = '统计加载失败，请刷新重试。' + error.message;
  }
}

function statisticsCharts(data) {
  const {frames, statuses, progress, classes, positive} = data;
  const reviewed = statuses.confirmed + statuses.ignored;
  const covered = reviewed + statuses.pending;
  const ratio = n => frames ? (100*n/frames).toLocaleString('zh-CN',{maximumFractionDigits:3})+'%' : '—';
  const metric = (name,value,detail) =>
    `<div><span>${name}</span><strong>${value}</strong><small>${detail}</small></div>`;
  const colors = {confirmed:'#13835d', ignored:'#8970bc', pending:'#347fca', rejected:'#d98038', missing:'#cdd8e2'};
  const bars = Object.entries(colors).map(([key,color]) =>
    `<i style="background:${color};width:${frames ? statuses[key]*100/frames : 0}%"></i>`).join('');
  const rows = Object.entries(colors).map(([key,color]) =>
    `<div class="stat-row"><span><i style="background:${color}"></i>${coverageLabels[key]}</span>
      <b>${count(statuses[key])}</b><span>${ratio(statuses[key])}</span></div>`).join('');
  const labelKeys = new Map(Object.entries(state.bootstrap.dtq_classes).map(([key,name]) => [name,key]));
  const labels = Object.entries(classes).map(([label,n]) =>
    `<div class="stat-label" data-label="${esc(labelKeys.get(label))}"><span>${esc(label)}</span><div class="stat-track">
      <i style="width:${positive ? n*100/positive : 0}%"></i></div><b>${count(n)}</b></div>`).join('');
  const minutes = Math.round(data.seconds/60);
  return `<section class="stat-summary">
    ${metric('在库视频',count(data.videos)+' 部',Math.floor(minutes/60)+' 小时 '+minutes%60+' 分钟')}
    ${metric('原片总帧数',count(frames),count(frames-reviewed)+' 帧待处理')}
    ${metric('标注覆盖率',ratio(covered),count(covered)+' 帧 · 含待复核')}
    ${metric('人工复核率',ratio(reviewed),count(reviewed)+' 帧 · 含难判已核')}
    </section>
    <div class="stat-charts"><section><h2>原片帧状态</h2>
    <div class="stat-track">${bars}</div>${rows}
    <h3>按视频统计人工复核进度</h3>
    <p>整片完成 ${count(progress.complete)} 部　部分完成 ${count(progress.partial)} 部　尚未复核 ${count(progress.untouched)} 部</p>
    </section><section><h2>已确认病害分布</h2>
    <p>病害 ${count(positive)} 帧　正常 ${count(data.normal)} 帧${data.below_threshold ? '　低于阈值 '+count(data.below_threshold)+' 帧' : ''}</p>
    ${labels}
    <small>仅统计 DTQ 七类规范下的人工确认帧。分值 ≥ 0.5 计入对应类别，多标签帧在病害总数中只计一次。</small>
    </section></div>`;
}

const coverageLabels = {
  missing:'未标注', pending:'待复核', rejected:'已排除初标', ignored:'难判已核', confirmed:'已确认'
};

function frameStatus(row) {
  if (!row) return 'missing';
  if (row.status === 'rejected') return 'rejected';
  if (row.kind === 'v4_inferred') return 'missing';
  if (row.status === 'confirmed') return ignoredFrame(row) ? 'ignored' : 'confirmed';
  if (row.kind === 'human') return 'pending';
  return Object.values(row.scores).some(score => score > 0) ? 'pending' : 'missing';
}

function checkCoverage(frameCount, rows) {
  const totals = Object.fromEntries(Object.keys(coverageLabels).map(key=>[key,0]));
  const intervals = [];
  let firstGap = -1;
  for (let i=0; i<frameCount; i++) {
    const row = rows.get(i);
    const status = frameStatus(row);
    totals[status]++;
    if (firstGap < 0 && (status==='missing' || status==='rejected' ||
        (status==='pending' && !Object.values(row.scores).some(score=>score>0)))) firstGap=i;
    const last = intervals.at(-1);
    if (last?.status === status) last.end=i;
    else intervals.push({start:i,end:i,status});
  }
  const reviewed = totals.confirmed + totals.ignored;
  return {totals, intervals, reviewed, remaining:frameCount-reviewed, firstGap};
}

function showFirstGap() {
  const button = $('#first-gap');
  button.disabled = state.firstGap < 0;
  button.innerHTML = button.disabled ? (state.coverage.remaining ? '待人工复核' : '全片已复核') :
    `首个未标注帧 #${state.firstGap} <kbd>U</kbd>`;
  $('#coverage-open').textContent = '完整性检查 · ' + count(state.coverage.remaining) + ' 帧待处理';
}

function openCoverage() {
  if (!state.still || state.framePlayback) selectFrame(playbackIndex(),true);
  const dialog = $('#coverage-dialog');
  const filter = $('#coverage-filter');
  const list = $('#coverage-list');
  const {pts,frame_count:total} = state.video.meta;
  const {totals,intervals,reviewed,remaining} = state.coverage;
  const needsReview = interval => ['missing','rejected','pending'].includes(interval.status);
  const version = state.run ? $('#version-select').selectedOptions[0]?.textContent : '人工标注';
  $('#coverage-name').textContent = state.video.name + ' · ' + version;
  $('#coverage-summary').innerHTML = `
    <div><strong>已复核 ${count(reviewed)} / ${count(total)} 帧</strong>
      <span>${pct(reviewed/total)} · 含难判 ${count(totals.ignored)} 帧</span></div>
    <progress value="${reviewed}" max="${total}"></progress>
    <p>按当前版本已保存的逐帧记录统计，含首尾帧。仅有候选区间的帧仍需复核。</p>`;
  filter.innerHTML = `<option value="todo">全部待处理（${count(remaining)} 帧）</option>` +
    Object.entries(coverageLabels).map(([key,label])=>
      `<option value="${key}">${label}（${count(totals[key])} 帧）</option>`).join('');
  let page=0;
  let visible=[];
  const pageSize=8;
  function draw() {
    const pages=Math.ceil(visible.length/pageSize);
    $('#coverage-total').textContent=count(visible.length)+' 个连续区间';
    $('#coverage-pages').hidden=pages<=1;
    $('#coverage-prev').disabled=page===0;
    $('#coverage-next').disabled=page+1>=pages;
    $('#coverage-page').textContent=(page+1)+' / '+pages;
    const offset=page*pageSize;
    list.innerHTML = visible.slice(offset,offset+pageSize).map(({start,end,status},i)=>
      `<div class="coverage-row">
        <span data-status="${status}">${coverageLabels[status]}</span>
        <div><strong>#${start}${start===end?'':' – #'+end}</strong>
          <small>${precise(pts[start])}${start===end?'':' – '+precise(pts[end])}</small></div>
        <span>${count(end-start+1)} 帧</span>
        <button data-jump="${offset+i}">定位</button>
        <button data-select="${offset+i}">选中区间</button>
      </div>`).join('') || `<p class="coverage-empty">${filter.value==='todo'?'全片已复核，已确认的难判帧计入覆盖。':'当前版本没有此类区间。'}</p>`;
    list.scrollTop=0;
  }
  filter.onchange=()=>{
    visible=intervals.filter(item=>filter.value==='todo'?needsReview(item):item.status===filter.value);
    page=0;
    draw();
  };
  $('#coverage-prev').onclick=()=>{page--;draw()};
  $('#coverage-next').onclick=()=>{page++;draw()};
  list.onclick=event=>{
    const button=event.target.closest('button');
    if (!button || !dirtyGuard()) return;
    if (!$('#resize-edit').hidden && !confirm('放弃未保存的边界调整并定位到检查结果？')) return;
    const {start,end}=visible[button.dataset.jump ?? button.dataset.select];
    dialog.close();
    state.range=button.hasAttribute('data-select') ? {start,end} : {};
    selectFrame(start,true);
  };
  filter.onchange();
  dialog.showModal();
}
function playbackIndex() {
  return state.still || state.framePlayback ? state.selected : nearIndex($('#player').currentTime);
}

function stopFramePlayback() {
  clearTimeout(state.framePlayback?.timer);
  state.framePlayback = null;
}

function playFrames(meta, rate) {
  const session = {};
  state.framePlayback = session;
  const still = $('#still-frame');
  const videoId = encodeURIComponent(state.video.id);
  const active = () => state.framePlayback === session && still.isConnected;
  const show = async index => {
    if (!active()) return;
    const start = performance.now();
    const frame = new Image();
    frame.src = `/api/videos/${videoId}/frames/${index}${previewQuery(state.video)}`;
    try {
      await frame.decode();
    } catch {
      if (active()) {
        selectFrame(state.selected, true);
        toast(`第 ${index} 帧加载失败，逐帧播放已暂停`, true);
      }
      return;
    }
    if (!active()) return;
    const remaining = 1000 / rate - (performance.now() - start);
    session.timer = setTimeout(() => {
      if (!active()) return;
      still.src = frame.src;
      state.selected = index;
      rememberPosition();
      $('#stage-badge').textContent = '逐帧播放 #' + index;
      $('#timecode').textContent = precise(meta.pts[index]);
      $('#frame-number').value = index;
      moveCursor(meta.pts[index]);
      if (index === meta.frame_count - 1) selectFrame(index, true);
      else show(index + 1);
    }, Math.max(0, remaining));
  };
  $('#stage-badge').textContent = '逐帧播放 #' + state.selected;
  show(state.selected === meta.frame_count - 1 ? 0 : state.selected + 1);
}

function setPlayback(playing) {
  const toggle = $('#toggle-video');
  toggle.innerHTML = icon(playing ? 'pause' : 'play');
  toggle.title = playing ? '暂停并查看原始帧' : '播放';
  toggle.setAttribute('aria-label', playing ? '暂停' : '播放');
  $('.inspector').inert = playing;
  $('.inspector').classList.toggle('playing', playing);
}

function drawManualTrack() {
  const track = $('#manual-track');
  if (!track || track.dataset.version === String(state.timeline.version)) return;
  track.dataset.version = state.timeline.version;
  const {pts, duration} = state.video.meta;
  track.innerHTML = state.timeline.segments.map(({start,end}, position) => {
    const row = state.rowMap.get(start);
    const style = ignoredFrame(row) ? 'ignored' : row.status !== 'confirmed' ? 'pending'
      : row.scores.normal >= .5 ? 'normal' : 'damage';
    const label = Object.entries(currentClasses()).filter(([key]) => row.scores[key] >= .5)
      .map(([,name])=>name).join('、') || '待核';
    const title = '#' + start + '–' + end + ' · ' + label;
    const left = 100 * pts[start] / duration;
    const width = 100 * ((pts[end+1] ?? duration)-pts[start]) / duration;
    return `<button data-piece="${position}" class="${style}" title="${esc(title)}"
      aria-label="${esc(title)}" style="left:${left}%;width:${width}%"></button>`;
  }).join('');
}

function selectPiece(index) {
  const segment = state.timeline.segments[index];
  if (!segment || !dirtyGuard()) return;
  state.range = {...segment, piece:index};
  const frame = playbackIndex();
  selectFrame(frame>=segment.start && frame<=segment.end ? frame : segment.start, true);
}

function updateEditingTools() {
  drawManualTrack();
  const {start,end,piece} = state.range;
  const saved = state.timeline.segments[piece];
  const changed = saved && (saved.start !== start || saved.end !== end);
  const next = state.timeline.segments[piece+1];
  $('#undo-edit').disabled = !state.timeline.undo;
  $('#redo-edit').disabled = !state.timeline.redo;
  $('#split-edit').disabled = !saved || changed || state.selected<=start || state.selected>end;
  $('#merge-edit').disabled = !saved || changed || next?.start !== end+1;
  $('#resize-edit').hidden = !changed;
  $('#pick-edit').disabled = !state.timeline.segments.some(s=>s.start<=state.selected && state.selected<=s.end);
  const track = $('#manual-track');
  track.querySelector('.selected')?.classList.remove('selected');
  if (saved) track.children[piece].classList.add('selected');
}

async function changeTimeline(action) {
  if (state.dirty) throw Error('请先保存当前帧的评分和备注');
  if (!state.still) selectFrame(playbackIndex(),true);
  const {piece,start,end} = state.range;
  const saved = state.timeline.segments[piece];
  const body = {version:state.timeline.version,action};
  if (['resize','split','merge'].includes(action)) {
    if (!saved) throw Error('请先选中人工区间');
    Object.assign(body,saved);
    if (action==='resize') Object.assign(body,{new_start:start,new_end:end});
    if (action==='split') body.at=state.selected;
  }
  const shell = $('#shell');
  shell.inert = true;
  try {
    const result = await api('/api/videos/'+encodeURIComponent(state.video.id)+'/timeline',
      {method:'POST',body:JSON.stringify(body)});
    state.range = {};
    await loadRows();
    const selected = state.timeline.segments.findIndex(s=>s.start<=result.focus && result.focus<=s.end);
    if (selected>=0) state.range={...state.timeline.segments[selected],piece:selected};
    selectFrame(result.focus,true);
    toast({resize:'边界已保存',split:'已拆分区间',merge:'已合并区间',undo:'已撤销',redo:'已重做'}[action]);
  } finally {
    shell.inert=false;
  }
}

function bindTimeline() {
  const track = $('#manual-track');
  track.onclick = event => {
    const button=event.target.closest('[data-piece]');
    if (button) selectPiece(Number(button.dataset.piece));
  };
  $('#pick-edit').onclick = () => {
    const frame = playbackIndex();
    selectPiece(state.timeline.segments.findIndex(s=>s.start<=frame && frame<=s.end));
  };
  for (const action of ['split','merge','resize','undo','redo']) {
    $('#'+action+'-edit').onclick=handle(()=>changeTimeline(action));
  }
  for (const surface of $$('#anomaly-timeline,#road-timeline,#ruler,[data-edge]')) {
    surface.onpointerdown = down => {
      if (down.button!==0 || !down.isPrimary || $('#shell').inert) return;
      down.preventDefault();
      const box = $('#anomaly-timeline').getBoundingClientRect();
      const frameAt = x => nearIndex(Math.max(0,Math.min(1,(x-box.left)/box.width))*state.video.meta.duration);
      const edge = surface.dataset.edge;
      const initial = {...state.range};
      const first = frameAt(down.clientX);
      let moved = false;
      surface.setPointerCapture(down.pointerId);
      const move = event => {
        if (!moved && Math.abs(event.clientX-down.clientX)<(edge?1:3)) return;
        moved=true;
        const frame=frameAt(event.clientX);
        if (edge) {
          const delta=(event.clientX-down.clientX)/box.width*state.video.meta.duration;
          const bound=nearIndex(state.video.meta.pts[initial[edge]]+delta+1e-8);
          state.range[edge]=edge==='start'?Math.min(initial.end,bound):Math.max(initial.start,bound);
        } else {
          state.range={start:Math.min(first,frame),end:Math.max(first,frame)};
        }
        renderRange();
      };
      const finish = event => {
        surface.onpointermove=surface.onpointerup=surface.onpointercancel=surface.onlostpointercapture=null;
        if (event.type!=='pointerup') {
          state.range=initial;
          renderRange();
          return;
        }
        move(event);
        const target=edge ? state.range[edge] : frameAt(event.clientX);
        if (state.dirty && moved) {
          renderRange();
          return;
        }
        selectFrame(target);
      };
      surface.onpointermove=move;
      surface.onpointerup=surface.onpointercancel=surface.onlostpointercapture=finish;
    };
  }
}

function bindRange() {
  bindTimeline();
  state.range = {};
  function mark(side) {
    if (!state.still) selectFrame(playbackIndex(), true);
    state.range[side] = state.selected;
    renderRange();
  }
  $('#mark-in').onclick = () => mark('start');
  $('#mark-out').onclick = () => mark('end');
  $('#clear-range').onclick = () => {
    state.range = {};
    renderRange();
  };
  $('#apply-range').onclick = handle(() => saveFrame('confirmed', true));
}

function renderRange() {
  const {start, end} = state.range;
  const {pts, duration} = state.video.meta;
  updateEditingTools();
  const band = $('#selection-band');
  const apply = $('#apply-range');
  const complete = start != null && end != null;
  const valid = complete && start <= end;
  const count = end - start + 1;
  $('#clear-range').disabled = start == null && end == null;
  const display = index => index == null ? '待选' : precise(pts[index]);
  const output = $('#range-description');
  output.textContent = $('#clear-range').disabled ? '拖选区间 · 含首尾帧' : display(start) + ' – ' + display(end);
  if (complete) output.textContent += valid ? ' · ' + count + ' 帧' : ' · 终点早于起点';
  band.hidden = !valid;
  apply.hidden = !valid || !$('#resize-edit').hidden;
  if (!valid) return;
  band.style.left = 100 * pts[start] / duration + '%';
  band.style.width = 100 * ((pts[end + 1] ?? duration) - pts[start]) / duration + '%';
  apply.textContent = '确认选区 ' + count + ' 帧';
  apply.disabled = state.selected < start || state.selected > end;
  apply.title = apply.disabled ? '请先定位到选区内的帧' : '用当前帧的分数和备注标注整个选区';
}

function stepFrame(delta) {
  const position = playbackIndex();
  selectFrame(Math.max(0, Math.min(state.video.meta.frame_count - 1, position + delta)));
}

function moveCursor(seconds) {
  $('#needle').style.left = 100 * seconds / state.video.meta.duration + '%';
  const active = state.intervals.findIndex(span => seconds >= span.start && seconds < span.end);
  if (state.activeCut === active) return;
  $('#cut-list .current')?.classList.remove('current');
  $('#cut-list').children[active]?.classList.add('current');
  state.activeCut = active;
}

async function startCascade() {
  if (!state.bootstrap.dtq_available) throw Error('DTQ 模型尚未就绪，可以直接人工标注');
  if (!dirtyGuard() || !confirm('启动 AI 初标？将使用 DINOv2 → TCN → Qwen 筛选候选区间。候选区间由人工复核，已有标注会保留。')) return;
  await api('/api/videos/'+encodeURIComponent(state.video.id)+'/cascade',{method:'POST'});
  state.dirty=false;
  state.jobs=await api('/api/jobs');
  await navigate('jobs');
}

function renderCascade() {
  const panel = $('#cascade-cuts');
  panel.hidden = false;
  const result = state.versions.find(job => job.id === state.run)?.config.result;
  const cuts = result?.intervals || [];
  let message = state.bootstrap.dtq_available ? '可启动 AI 初标，或直接人工标注' : 'DTQ 未配置，可直接人工标注';
  if (result) {
    message = cuts.length ? '点击区间选中对应原片帧' : '未检出候选，请人工检查';
    if (result.missing || result.status === 'completed_with_fallback') message += ' · 存在缺失证据，需人工复核';
  }
  panel.innerHTML = `<div class="cut-head"><strong>DTQ 候选 · ${cuts.length} 段</strong><span>${message}</span></div>
    <div class="dtq-list">${cuts.map((cut,i) => `<button data-interval="${i}">${precise(cut.start_s)} – ${precise(cut.end_s)}${cut.fallback ? ' · 需兜底' : ''}</button>`).join('')}</div>`;
  const track = $('#dtq-track');
  const duration = state.video.meta.duration;
  track.hidden = !cuts.length;
  track.innerHTML = '<span>DTQ</span>' + cuts.map((cut,i) =>
    `<button data-interval="${i}" title="${precise(cut.start_s)} – ${precise(cut.end_s)}" style="left:${100*cut.start_s/duration}%;width:${100*(cut.end_s-cut.start_s)/duration}%"></button>`).join('');
  track.onclick = panel.onclick = event => {
    const target = event.target.closest('[data-interval]');
    if (!target) return;
    const cut = cuts[target.dataset.interval];
    const pts = state.video.meta.pts;
    const start = pts.findIndex(t => t >= cut.start_s - 1e-7);
    const end = pts.findLastIndex(t => t < cut.end_s - 1e-7);
    if (start < 0 || end < start) return toast('这段时间内没有原始帧，请手动定位',true);
    if (!dirtyGuard()) return;
    state.range = {start, end};
    selectFrame(start,true);
  };
}

function renderCuts(intervals) {
  if (state.video.library === 'production') renderCascade();
  const m = state.video.meta;
  const ruler = $('#ruler');
  const divisions = Math.max(2, Math.floor(ruler.clientWidth / 82));
  const tick = t => m.duration < divisions ? t.toFixed(2) + 's' : time(t);
  ruler.innerHTML = Array.from({length: divisions + 1}, (_, i) =>
    `<span>${tick(m.duration * i / divisions)}</span>`).join('');
  const list = $('#cut-list');
  if (JSON.stringify(state.intervals) !== JSON.stringify(intervals) || !list.childNodes.length) {
    state.intervals = intervals;
    state.activeCut = -1;
    list.innerHTML = intervals.map((span, i) =>
      `<button data-cut="${i}" title="定位到第 ${nearIndex(span.start)} 帧">
        <span>${precise(span.start)} – ${precise(span.end)}</span>
        <b>${(span.end - span.start).toFixed(2)} s</b></button>`).join('') ||
      '<span class="hint">当前筛选条件下没有候选区间</span>';
  }
  moveCursor(state.still || state.framePlayback ? m.pts[state.selected] : $('#player').currentTime);
}

function showReviewFrame(index) {
  const video = state.video;
  const query = previewQuery(video);
  const still = $('#still-frame');
  const source = query ? '去隔行帧' : '原始帧';
  still.alt = '当前' + source;
  still.src = `/api/videos/${encodeURIComponent(video.id)}/frames/${index}${query}`;
  $('#stage-badge').textContent = source + ' #' + index;
}

function bindSourceSwitch(player, pauseAtFrame) {
  const group = $('#source-switch');
  if (!group) return;
  const video = state.video;
  const buttons = group.querySelectorAll('button');
  for (const button of buttons) {
    button.onclick = handle(async () => {
      if (button.getAttribute('aria-pressed') === 'true' || group.hasAttribute('aria-busy')) return;
      pauseAtFrame();
      const frame = state.selected;
      const enhanced = button.dataset.enhanced === 'true';
      const query = enhanced ? '?enhanced=true' : '';
      const base = '/api/videos/' + encodeURIComponent(video.id);
      const image = new Image();
      group.setAttribute('aria-busy', 'true');
      try {
        image.src = base + '/frames/' + frame + query;
        await image.decode();
        if (!player.isConnected || state.video !== video || !state.still || state.selected !== frame) return;
        video.previewEnhanced = enhanced;
        player.src = base + '/media' + query;
        showReviewFrame(frame);
        for (const option of buttons) option.setAttribute('aria-pressed', String(option === button));
      } catch {
        if (player.isConnected) toast('对照画面加载失败，已保留当前版本。', true);
      } finally {
        group.removeAttribute('aria-busy');
      }
    });
  }
}

function bindTransport(meta) {
  const player = $('#player');
  const still = $('#still-frame');
  const field = $('#frame-number');
  const pauseAtFrame = () => {
    if (player.isConnected && !state.still) selectFrame(playbackIndex(), true);
  };
  bindSourceSwitch(player, pauseAtFrame);
  $('#coverage-open').onclick = openCoverage;
  $('#first-gap').onclick = () => {
    if (state.firstGap < 0 || !dirtyGuard()) return;
    state.range = {};
    selectFrame(state.firstGap, true);
  };
  const mode = $('#play-mode');
  player.dataset.clip = state.video.id;
  const saved = readPosition(state.video);
  if (saved && Array.from(mode.options).some(option => option.value === saved.mode)) {
    mode.value = saved.mode;
  }
  mode.onchange = () => {
    const playing = !state.still;
    pauseAtFrame();
    rememberPosition();
    mode.blur();
    if (playing) $('#toggle-video').click();
  };
  $('#prev-frame').onclick = () => stepFrame(-1);
  $('#next-frame').onclick = () => stepFrame(1);
  field.onchange = () => {
    selectFrame(Math.min(meta.frame_count - 1, Math.max(0, Number(field.value) || 0)));
    field.value = state.selected;
  };
  field.onfocus = pauseAtFrame;
  $('#toggle-video').onclick = async () => {
    if (!state.still) return pauseAtFrame();
    if (!dirtyGuard()) return;
    state.dirty = false;
    state.still = false;
    setPlayback(true);
    if (Number(mode.value)) return playFrames(meta, Number(mode.value));
    $('#stage-badge').textContent = '正在加载视频';
    try {
      player.currentTime = state.selected === meta.frame_count - 1 ? 0 : meta.pts[state.selected];
      await player.play();
    } catch (error) {
      if (state.still || state.framePlayback || !player.isConnected) return;
      selectFrame(state.selected, true);
      toast('播放失败，可继续逐帧复核。', true);
    }
  };
  player.onplaying = () => {
    if (state.still || state.framePlayback || !player.isConnected) return;
    still.classList.add('hidden');
    $('#stage-badge').textContent = '播放中';
  };
  player.onended = () => { if (!state.framePlayback) pauseAtFrame(); };
  player.ontimeupdate = () => {
    if (state.still || state.framePlayback || !player.isConnected) return;
    field.value = nearIndex(player.currentTime);
    rememberPosition();
    $('#timecode').textContent = precise(player.currentTime);
    moveCursor(player.currentTime);
  };
  still.onerror = () => {
    if (state.still && still.isConnected) $('#stage-badge').textContent = '原帧读取失败，请重新定位';
  };
  $('#cut-list').onclick = event => {
    const button = event.target.closest('[data-cut]');
    if (button) selectFrame(nearIndex(state.intervals[button.dataset.cut].start));
  };
  for (const [button, panel] of [['#filter-button', '#filters'], ['#show-anchors', '#anchor-strip']]) {
    $(button).onclick = () => {
      const hidden = $(panel).classList.toggle('hidden');
      $(button).setAttribute('aria-expanded', String(!hidden));
      if (!hidden) $(panel).scrollIntoView({block: 'nearest'});
    };
  }
}

function anchors(){return state.rows.filter(r=>r.kind!=='v4_inferred')}
function renderAnchors(){const rows=anchors();$('#anchor-count').textContent=rows.length+' 帧';let start=Math.max(0,rows.findIndex(r=>r.frame_index>=state.selected)-12);if(start<0)start=0;$('#anchor-strip').innerHTML=rows.slice(start,start+48).map(r=>`<button data-anchor="${r.frame_index}" class="${r.frame_index===state.selected?'selected':''} ${state.classes.some(k=>r.scores[k]>=state.threshold)?'positive':''}">${precise(state.video.meta.pts[r.frame_index])}${r.status==='confirmed'?' ✓':''}</button>`).join('')||'<span class="hint">尚无观测标注。可以直接标注当前帧，或创建 AI 初标任务。</span>';$$('[data-anchor]').forEach(b=>b.onclick=()=>selectFrame(Number(b.dataset.anchor)))}
function selectFrame(index,force=false){if(!force&&!dirtyGuard())return;stopFramePlayback();showFirstGap();index=Math.round(index);state.selected=index;state.dirty=false;state.still=true;$('#player').pause();rememberPosition();$('#still-frame').classList.remove('hidden');showReviewFrame(index);setPlayback(false);renderRange();$('#timecode').textContent=precise(state.video.meta.pts[index]);$('#frame-number').value=index;const row=state.rowMap.get(index);const scores=row?.scores||zeroScores();$('#scores').innerHTML=Object.entries(currentClasses()).map(([k,n])=>`<label class="score-row" data-label="${esc(k)}"><span class="score-label"><i class="score-dot"></i>${esc(n)}</span><meter min="0" max="1" value="${scores[k]}"></meter><input data-score="${k}" type="number" min="0" max="1" step=".05" value="${scores[k]}" aria-label="${esc(n)}置信度"></label>`).join('');$('#review-note').value=row?.note||'';$('#source-label').textContent=row?`${kindNames[row.kind]||row.kind} · ${row.revision?'人工版本 '+row.revision:'原始判断'}`:'此帧尚未标注';$('#save-state').className='pill '+(row?.status==='confirmed'?'':row?.status==='rejected'?'gray':'amber');$('#save-state').textContent=ignoredFrame(row)?'难判 · 已复核':row?.status==='confirmed'?'已确认':row?.status==='rejected'?'已排除':'待复核';$('#original-note').innerHTML=row?.ai_scores?Object.entries(row.ai_scores).filter(([,s])=>s>0).map(([k,s])=>`${esc(currentClasses()[k])} ${s.toFixed(2)}`).join(' · ')+'<p>'+esc(row.ai_note||'无额外备注')+'</p>':'没有 AI 原始判断';const dirty=()=>{state.dirty=true;$('#save-state').textContent='未保存';$('#save-state').className='pill amber'};$$('[data-score]').forEach(x=>x.oninput=()=>{x.previousElementSibling.value=x.value;dirty()});$('#review-note').oninput=dirty;renderAnchors();renderTimeline();}
async function saveFrame(status, batch = false) {
  const index = state.selected;
  const fields = $$('[data-score]');
  if (fields.some(x => x.value === '' || x.valueAsNumber < 0 || x.valueAsNumber > 1)) {
    throw Error('每项置信度都须填写 0～1 之间的数值');
  }
  const scores = Object.fromEntries(fields.map(x => [x.dataset.score, x.valueAsNumber]));
  if (scores.normal >= .5 && Object.entries(scores).some(([key, value]) => key !== 'normal' && value >= .5)) {
    throw Error('正常达到 0.5 时，其他各项必须低于 0.5');
  }
  if (isDtq() && status==='confirmed') {
    if (Math.max(...Object.values(scores)) < .5) throw Error('请指定病害、正常或难判，或存为待核');
    if (scores.unclear_visibility >= .5 && Object.entries(scores).some(([k,v])=>k!=='unclear_visibility' && v>=.5))
      throw Error('难判与明确病害不能同时达到 0.5');
  }
  const payload = {scores, note: $('#review-note').value};
  const revision = frame => state.rowMap.get(frame)?.revision || 0;
  let path = '/api/videos/' + encodeURIComponent(state.video.id);
  if (batch) {
    const {start, end} = state.range;
    if (!(start <= index && index <= end)) throw Error('请先定位到选区内的帧');
    const count = end - start + 1;
    const revisions = Array.from({length: count}, (_, offset) => revision(start + offset));
    const edited = revisions.filter(value => value > 0).length;
    const summary = `将第 ${index} 帧的全部评分和备注应用到第 ${start}–${end} 帧，共 ${count} 帧，全部标为${isDtq() && scores.unclear_visibility >= .5 ? '难判并忽略' : '已确认'}。`;
    if (!window.confirm(summary + `\n其中已有 ${edited} 帧人工标注会被覆盖。确认保存？`)) return;
    path += '/review-range';
    Object.assign(payload, {start_frame:start, end_frame:end, expected_revisions:revisions});
  } else {
    path += '/frames/' + index + '/review';
    Object.assign(payload, {status, expected_revision:revision(index)});
  }
  const shell = $('#shell');
  shell.inert = true;
  try {
    const result = await api(path+'?version='+state.timeline.version, {method:'PUT', body:JSON.stringify(payload)});
    state.dirty = false;
    state.range = {};
    try {
      await loadRows();
    } catch {
      throw Error('标注已保存，重新读取失败，请刷新页面');
    }
    if (batch) {
      const piece=state.timeline.segments.findIndex(s=>s.start===payload.start_frame && s.end===payload.end_frame);
      if (piece>=0) state.range={...state.timeline.segments[piece],piece};
    }
    selectFrame(index, true);
    toast(batch ? `已确认 ${result.count} 帧` : '当前帧已保存');
  } finally {
    shell.inert = false;
  }
}
function filtersChanged(){state.threshold=Number($('#threshold').value);state.gap=Math.min(10,Math.max(0,Number($('#gap').value)||0));state.keepUnknown=$('#keep-unknown').checked;state.classes=$$('[data-class]:checked').map(x=>x.dataset.class);$('#threshold-text').textContent=state.threshold.toFixed(2);renderTimeline();renderAnchors();}
function spans() {
  const {pts,duration}=state.video.meta;
  const result=[];
  let blocked=false;
  pts.forEach((start,i)=>{
    const row=state.rowMap.get(i);
    if (ignoredFrame(row)) {
      blocked=true;
      return;
    }
    const unknown=!row || row.status==='rejected' || row.scores.unclear_visibility>=.5 || Math.max(...Object.values(row.scores))===0;
    const positive=row && row.status!=='rejected' && state.classes.some(k=>row.scores[k]>=state.threshold);
    if (!positive && !(state.keepUnknown && unknown)) return;
    const end=pts[i+1] ?? duration;
    if (!blocked && result.length && start-result.at(-1).end<=state.gap+1e-9) result.at(-1).end=end;
    else result.push({start,end});
    blocked=false;
  });
  return result;
}
function renderTimeline(){if(!$('#anomaly-timeline'))return;const m=state.video.meta;for(const id of ['anomaly-timeline','road-timeline']){const el=$('#'+id),rect=el.getBoundingClientRect();el.width=Math.max(1,Math.round(rect.width*devicePixelRatio));const ctx=el.getContext('2d'),w=el.width,h=el.height;ctx.fillStyle='#e8e9e3';ctx.fillRect(0,0,w,h);if(id==='anomaly-timeline'){m.pts.forEach((t,i)=>{const r=state.rowMap.get(i);const unknown=!r||r.status==='rejected'||r.scores.unclear_visibility>=.5||Math.max(...Object.values(r.scores))===0;ctx.fillStyle=ignoredFrame(r)?'#8966b6':unknown?'#b9c4d8':state.classes.some(k=>r.scores[k]>=state.threshold)?'#e7a263':'#9ec8b5';const x=t/m.duration*w,end=(m.pts[i+1]??m.duration)/m.duration*w;ctx.fillRect(x,0,Math.max(.5,end-x),h)});}else{ctx.fillStyle='#b9c4d8';ctx.fillRect(0,0,w,h);(m.road_intervals||[]).forEach(r=>{ctx.fillStyle=r.value===0?'#9bbfb3':r.value===1?'#d7b182':'#b9c4d8';ctx.fillRect(r.start_s/m.duration*w,0,(r.end_s-r.start_s)/m.duration*w,h)})}}const intervals=spans(),total=intervals.reduce((s,r)=>s+r.end-r.start,0);$('#keep-ratio').textContent=pct(total/m.duration);$('#keep-text').textContent=`${intervals.length} 段 · ${total.toFixed(1)} 秒`;renderCuts(intervals);}
function exportFile(format,confirmedOnly=false){if(state.dirty){toast('请先保存当前帧的修改再导出',true);return}const params=new URLSearchParams({format,threshold:state.threshold,gap:state.gap,classes:state.classes.join(','),keep_unknown:state.keepUnknown});if(confirmedOnly)params.set('confirmed_only','true');if(state.run)params.set('run_id',state.run);const a=document.createElement('a');a.href=`/api/videos/${state.video.id}/export?${params}`;a.download='';a.click();}
let jobTarget;
async function openJob(batch = null) {
  const production = batch?.library === 'production';
  const dialog = $('#job-dialog');
  const form = $('#job-form');
  const training = $('#training-options');
  const taxonomy = batch || isDtq() ? 'dtq-v1' : 'legacy';
  if (!production) {
    const [skills, runtime] = await Promise.all([
      api('/api/skills?taxonomy=' + taxonomy), api('/api/model-runtime')
    ]);
    state.runtime = runtime;
    $('#job-provider').innerHTML = state.bootstrap.providers.map(p =>
      `<option value="${p.id}" ${p.configured?'':'disabled'}>${esc(p.name)}${p.configured?'':' · 未配置'}</option>`).join('');
    const configured = state.bootstrap.providers.filter(p => p.configured);
    const first = batch ? configured.find(p => !p.external) || configured[0] : configured[0];
    if (first) $('#job-provider').value = first.id;
    $('#job-skills').innerHTML = skills.filter(s=>s.enabled).map(s =>
      `<label><input type="checkbox" value="${esc(s.id)}" checked>${esc(s.name)}</label>`).join('');
  }
  jobTarget = {batch, videoId:batch ? null : state.video.id};
  training.hidden = training.disabled = production;
  $('#production-options').hidden = !production;
  $('#batch-options').hidden = !batch;
  $('#include-existing').checked = false;
  $('#job-dialog h2').textContent = batch ? '批量 AI 初标' : '创建初标任务';
  $('#job-video-name').textContent = batch
    ? (production ? '生产库' : '训练库') + ' · 已选 ' + batch.ids.length + ' 部视频'
    : state.video.name;
  $('#job-message').textContent = '';
  $('#job-preview').hidden = true;
  form.querySelector('[type=submit]').textContent = batch ? '核对任务' : '开始 AI 初标';
  if (production) {
    form.querySelector('[type=submit]').disabled = !state.bootstrap.dtq_available;
    if (!state.bootstrap.dtq_available) $('#job-message').textContent = 'DTQ 模型暂未就绪';
  } else providerHint();
  dialog.showModal();
}

function resetPreview() {
  if (!jobTarget?.batch) return;
  jobTarget.confirmation = null;
  $('#job-preview').hidden = true;
  $('#job-message').textContent = '';
  $('#job-form [type=submit]').textContent = '核对任务';
  if (jobTarget.batch.library==='production') {
    $('#job-form [type=submit]').disabled = !state.bootstrap.dtq_available;
  } else providerHint();
}

function trainingSettings() {
  const skills = $$('#job-skills input:checked').map(x=>x.value);
  if (!skills.length) throw Error('至少选择一个病害规则');
  const sampling = $('#job-sampling').value;
  return {provider:$('#job-provider').value, sampling,
    fps:sampling==='every_frame' ? 1 : Number($('#job-fps').value), skill_ids:skills};
}

function showJobPreview(result, settings) {
  jobTarget.confirmation = result.confirmation;
  const preview = $('#job-preview');
  const skipped = result.skipped.map(item =>
    `<li>${esc(item.name)} · ${esc(item.reason)}</li>`).join('');
  const external = settings && state.bootstrap.providers.find(p=>p.id===settings.provider)?.external;
  preview.innerHTML = `<strong>将入队 ${result.count} 部${settings?' · '+count(result.frames)+' 帧':''}</strong>
    ${skipped?`<details><summary>跳过 ${result.skipped.length} 部，查看原因</summary><ul>${skipped}</ul></details>`:''}
    ${external && result.count?'<p>提交后将向 DeepSeek API 发送上述采样帧，产生接口费用。</p>':''}`;
  preview.hidden = false;
  const submit = $('#job-form [type=submit]');
  submit.textContent = result.count ? '确认入队 ' + result.count + ' 部' : '没有可提交的视频';
  submit.disabled = !result.count;
  submit.scrollIntoView({block:'nearest'});
}

async function submitJob(event) {
  event.preventDefault();
  const form = event.currentTarget;
  if (form.inert) return;
  const {batch, videoId, confirmation} = jobTarget;
  form.inert = true;
  $('#job-message').textContent = '';
  let message = '任务已进入队列，模型就绪后自动分析，完成后可复核初标';
  try {
    const settings = batch?.library==='production' ? null : trainingSettings();
    if (batch) {
      const body = {...batch, settings, confirmation, include_existing:$('#include-existing').checked};
      const result = await api('/api/jobs/batch',{method:'POST',body:JSON.stringify(body)});
      if (!confirmation) return showJobPreview(result, settings);
      selectedVideos.clear();
      message = '已入队 ' + result.count + ' 部，跳过 ' + result.skipped.length + ' 部';
    } else {
      await api('/api/videos/'+encodeURIComponent(videoId)+'/jobs',{method:'POST',body:JSON.stringify(settings)});
    }
    $('#job-dialog').close();
  } catch (error) {
    resetPreview();
    $('#job-message').textContent = error.message;
    return;
  } finally {
    form.inert = false;
  }
  state.jobsFilter='all';
  toast(message);
  state.jobs=await api('/api/jobs');
  await navigate('jobs');
}
function providerHint(){const p=state.bootstrap.providers.find(p=>p.id===$('#job-provider').value);$('#provider-hint').textContent=p?.configured?(p.external?'本次任务会将选中的视频帧发送到 DeepSeek API，并产生接口费用。':state.runtime?.managed?'按剩余显存分配任务，同一 GPU 可并行初标；显存不足时排队，空闲后释放模型。':'使用服务器配置的 Qwen-VL 视觉模型服务。'):'尚未配置可用的视觉模型，请先查看服务设置。';$('#job-form button[type=submit]').disabled=!p?.configured;}
function jobCard(j){
  if (j.config.provider === 'dtq') {
    const active = ['running','queued','cancelling'].includes(j.status);
    const result = j.config.result;
    const label = stageNames[j.stage] || statusNames[j.status];
    const summary = result ? result.intervals.length+' 个候选区间 · '+result.qwen_samples+' 个 Qwen 采样点' : j.error || 'DINOv2 → TCN → Qwen';
    return `<article class="job-card"><div class="job-card-heading"><h3>DTQ · ${esc(j.video_name)}</h3><span>${esc(label)}</span></div>
      <div class="job-card-body"><span>${esc(summary)}</span><div class="job-card-actions">
      <button data-job-video="${esc(j.video_id)}" data-run="${j.id}">人工复核</button>
      ${active ? `<button data-cancel="${j.id}">停止任务</button>` : !result ? `<button data-resume="${j.id}">重新运行</button>` : ''}
      </div></div></article>`;
  }
  const active=['queued','running','cancelling'].includes(j.status);
  const resumable=['failed','cancelled','interrupted'].includes(j.status);
  const blocked=state.jobs.some(other=>other.id!==j.id&&other.video_id===j.video_id&&['queued','running','cancelling'].includes(other.status));
  const done=Math.min(j.total,Math.max(0,j.done||0)), remaining=Math.max(0,j.total-done), ratio=j.total?100*done/j.total:0;
  const provider=state.bootstrap.providers.find(p=>p.id===j.config.provider);
  const model=j.config.model||provider?.model||provider?.name||j.config.provider;
  const label=['running','queued'].includes(j.status)?(stageNames[j.stage]||statusNames[j.status]):(statusNames[j.status]||j.status);
  const assigned=j.execution?.gpus?.length?`<span class="job-gpu">GPU ${esc(j.execution.gpus.join(' + '))}</span>`:'';
  const validation=/JSON|校验|正常不能|未启用类别/.test(j.error||'');
  const issue=validation?'标注输出需要重新校验':j.status==='cancelled'?'任务已停止':j.status==='interrupted'?'任务已中断':'本次分析未完成';
  const stamp=new Date(j.created).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false,timeZone:'Asia/Shanghai'});
  return `<article class="job-card" data-job-id="${esc(j.id)}"><div class="job-card-heading"><div class="job-video-title"><span class="job-video-icon">${icon('video')}</span><div><h3>${esc(j.video_name)}</h3><p>${esc(stamp)}<span>·</span>任务 ${esc(j.id.slice(0,8))}</p></div></div><span class="pill ${j.status==='failed'?'red':j.status==='completed'?'':active?'amber':'gray'}">${esc(label)}</span></div><div class="job-card-body"><div class="job-configuration"><span class="job-label">分析配置</span><strong>${esc(model)}</strong>${assigned}<p>${j.config.sampling==='every_frame'?'逐原始帧分析':esc(j.config.fps)+' FPS 抽帧'}<span>·</span>${j.config.skill_ids?.length||0} 类病害策略</p></div><div class="job-progress"><div><span class="job-label">已保存标注</span><strong>${count(done)} <small>/ ${count(j.total)} 帧</small></strong></div><div class="progress-track" role="progressbar" aria-label="已保存标注进度" aria-valuenow="${done}" aria-valuemin="0" aria-valuemax="${j.total}"><span style="width:${ratio}%"></span></div><p>${j.status==='completed'?'全部采样帧已完成':`剩余 ${count(remaining)} 帧`}<span>${ratio.toFixed(1)}%</span></p></div><div class="job-card-actions">${resumable?`<button class="primary" data-resume="${esc(j.id)}" ${blocked?'disabled title="此视频已有其他任务在运行"':''}>${done?'继续未完成帧':'重试任务'} ${icon('arrow')}</button>`:''}<button data-job-video="${esc(j.video_id)}" data-run="${esc(j.id)}">${done?'查看已保存结果':'打开视频'}</button>${['running','queued'].includes(j.status)?`<button class="text-button" data-cancel="${esc(j.id)}">停止任务</button>`:''}${!active?`<button class="text-button job-delete" data-delete-job="${esc(j.id)}">删除任务</button>`:''}</div></div>${j.error?`<div class="job-issue"><span class="job-issue-mark">!</span><div><strong>${esc(issue)}</strong><p>${done?`已保存的 ${count(done)} 帧可继续复核。`:'已分析但未通过校验的帧不会写入标注。'}${resumable?'可继续处理未完成的帧。':''}</p><details data-job-detail="${esc(j.id)}"><summary>查看原因</summary><p>${esc(j.error)}</p></details></div></div>`:''}</article>`;
}
function renderJobs(){
  const openDetails=new Set($$('[data-job-detail][open]').map(el=>el.dataset.jobDetail));
  const archived = new Set(state.videos.filter(v => v.library === 'archive').map(v => v.id));
  const visible=state.jobs.filter(j=>j.config.provider!=='import' && !archived.has(j.video_id));
  const groups={all:visible,active:visible.filter(j=>['queued','running','cancelling'].includes(j.status)),attention:visible.filter(j=>['failed','cancelled','interrupted'].includes(j.status)),completed:visible.filter(j=>j.status==='completed')};
  const selected=state.jobsFilter||'all';
  $('#content').innerHTML=head('标注任务','跟踪分析进度，复核已保存结果，继续未完成的帧。','<button data-view="library">'+icon('video')+' 选择视频</button>')+runtimePanel()+`<div class="jobs-overview"><div><span>进行中</span><strong>${groups.active.length}</strong></div><div class="${groups.attention.length?'needs-attention':''}"><span>需继续</span><strong>${groups.attention.length}</strong></div><div><span>已完成</span><strong>${groups.completed.length}</strong></div><p>已保存的标注随时可复核</p></div><div class="jobs-toolbar"><div class="tabs" role="group" aria-label="筛选任务">${[['all','全部'],['active','进行中'],['attention','需继续'],['completed','已完成']].map(([key,name])=>`<button data-jobs-filter="${key}" class="${key===selected?'active':''}" aria-pressed="${key===selected}">${name}<span>${groups[key].length}</span></button>`).join('')}</div><span>共 ${visible.length} 个 AI 任务</span></div><div class="job-cards">${groups[selected].map(jobCard).join('')||`<div class="empty"><h2>${visible.length?'此分类暂无任务':'还没有 AI 任务'}</h2><p>${visible.length?'切换分类查看其他任务。':'选择一个视频，创建 AI 初标任务。'}</p>${!visible.length?'<button data-view="library">前往视频库</button>':''}</div>`}</div><p class="jobs-footnote">${icon('check')}人工复核独立保存；继续任务仅分析尚未完成的帧。</p>`;
  $$('[data-job-detail]').forEach(el=>{el.open=openDetails.has(el.dataset.jobDetail)});
  $$('[data-jobs-filter]').forEach(b=>b.onclick=()=>{state.jobsFilter=b.dataset.jobsFilter;renderJobs()});
  $$('[data-job-video]').forEach(b=>b.onclick=handle(async()=>{await navigate('review',b.dataset.jobVideo);state.run=b.dataset.run;await loadRows();renderReview()}));
  $$('[data-resume]').forEach(b=>b.onclick=handle(async()=>{b.disabled=true;try{const result=await api('/api/jobs/'+b.dataset.resume+'/resume',{method:'POST'});state.jobs=await api('/api/jobs');renderJobs();toast(state.jobs.find(j=>j.id===b.dataset.resume)?.config.provider==='dtq'?'级联任务已重新排队':`任务已继续，保留 ${result.saved} 帧，待分析 ${result.remaining} 帧`)}finally{b.disabled=false}}));
  $$('[data-delete-job]').forEach(b=>b.onclick=handle(async()=>{const job=state.jobs.find(j=>j.id===b.dataset.deleteJob);if(!job)return;if(!window.confirm(`删除「${job.video_name}」的本次任务及其 ${job.done} 帧 AI 标注？\n视频、导入标注与人工复核会保留。此操作无法撤销。`))return;b.disabled=true;try{await api('/api/jobs/'+encodeURIComponent(job.id),{method:'DELETE'});state.jobs=await api('/api/jobs');state.videos=await api('/api/videos');if(state.video?.id===job.video_id){state.versions=await api('/api/jobs?video_id='+encodeURIComponent(job.video_id));state.video=await api('/api/videos/'+encodeURIComponent(job.video_id));if(state.run===job.id)state.run=state.video.active_run;await loadRows()}renderJobs();toast('任务已删除，视频与人工复核已保留')}finally{b.disabled=false}}));
  $$('[data-cancel]').forEach(b=>b.onclick=handle(async()=>{await api('/api/jobs/'+b.dataset.cancel+'/cancel',{method:'POST'});state.jobs=await api('/api/jobs');renderJobs()}));
}
function renderSkills(taxonomy='dtq-v1'){$('#content').innerHTML=head('病害 Skills','管理每类病害的判断依据、排除条件与标注策略。')+'<p class="section-intro">每个 Skill 定义一类异常的可见依据、排除条件与易混淆情形。修改后只影响新建任务；每次任务都会保存当时的策略快照。分类规则随任务发送给视觉模型。</p>'+`<div class="tabs taxonomy-tabs"><button data-schema="dtq-v1" class="${taxonomy==='dtq-v1'?'active':''}">DTQ 七类</button><button data-schema="legacy" class="${taxonomy==='legacy'?'active':''}">历史规范</button></div><div class="skill-grid">${state.skills.map((s,i)=>`<article class="skill-card" data-skill="${s.id}"><div class="panel-title"><div class="skill-icon">${['⌁','◡','▧','▱','≋','⠿','◇'][i]}</div><label><input type="checkbox" class="skill-enabled" ${s.enabled?'checked':''}>启用</label></div><label>策略名称<input class="skill-name" value="${esc(s.name)}" maxlength="100"></label><label>判断策略<textarea class="skill-instructions" minlength="10" maxlength="6000">${esc(s.instructions)}</textarea></label><div class="skill-footer"><span>版本 ${s.revision} · ${esc(s.id)}</span><button class="save-skill">保存策略 ↗</button></div></article>`).join('')}</div>`;$$('[data-schema]').forEach(button=>button.onclick=handle(async()=>{
    const schema=button.dataset.schema;
    state.skills=await api('/api/skills?taxonomy='+schema);
    if (state.view==='skills') renderSkills(schema);
  }));
  $$('[data-skill]').forEach(card=>card.querySelector('.save-skill').onclick=handle(async()=>{const s=state.skills.find(x=>x.id===card.dataset.skill);const r=await api('/api/skills/'+s.id,{method:'PUT',body:JSON.stringify({name:card.querySelector('.skill-name').value,instructions:card.querySelector('.skill-instructions').value,enabled:card.querySelector('.skill-enabled').checked,expected_revision:s.revision})});s.revision=r.revision;s.name=card.querySelector('.skill-name').value;s.instructions=card.querySelector('.skill-instructions').value;s.enabled=card.querySelector('.skill-enabled').checked;card.querySelector('.skill-footer span').textContent=`版本 ${s.revision} · ${s.id}`;toast('策略已保存，仅作用于新建任务')}));}
function renderSettings(){$('#content').innerHTML=head('服务设置','模型连接由服务器管理，密钥不会暴露在浏览器里。')+runtimePanel()+`<div class="panel"><div class="panel-title"><h3>模型服务</h3><span class="pill gray">配置状态 · 非健康探测</span></div><div class="model-grid">${state.bootstrap.providers.map(p=>`<div class="model-card"><span class="pill ${p.configured?'':'amber'}">${p.configured?'● 已配置':'○ 待接入'}</span><h3>${esc(p.name)}</h3><p class="hint">${p.external?'视频抽帧通过云端视觉 API 分析，按实际接口调用计费。':'连接本地 Qwen-VL 的兼容接口，图像由你指定的模型服务处理。'}</p><code>${esc(p.model)}</code><details class="model-config"><summary>查看连接配置说明</summary><p>${p.id==='qwen'?'QWEN_BASE_URL、QWEN_MODEL、可选 QWEN_API_KEY':'DEEPSEEK_API_KEY、DEEPSEEK_MODEL'}</p></details></div>`).join('')}</div></div><div class="panel"><h3>${state.bootstrap.access_mode==='intranet'?'内网访问':'访问配置'}</h3><div class="setting-row"><b>访问入口</b><span>${state.bootstrap.access_mode==='intranet'?'连接内网后访问 <a href="'+esc(state.bootstrap.access_url)+'">'+esc(state.bootstrap.access_url)+'</a>，无需公网域名或 SSH 端口转发。':'可部署在内网或公网服务器，按使用范围配置访问地址。'}</span></div><div class="setting-row"><b>团队登录</b><span>${state.bootstrap.access_mode==='intranet'?'已启用团队密码。内网访问者需要登录后才能查看视频、修改标注或启动任务。':state.bootstrap.local_preview?'当前为仅本机预览；内网共享时应先配置团队密码。':'已启用登录保护。'}</span></div><div class="setting-row"><b>视频与数据</b><span>上传视频、标注版本、策略和人工修改记录存入独立数据目录。定期备份该目录。</span></div><div class="setting-row"><b>标注流程</b><span>视频上传、AI 初标、人工复核与候选区间导出。</span></div><div class="setting-row"><b>原标注保护</b><span>导入的 v4 为独立副本。路段背景单独展示，人工修改不回写原始数据。</span></div></div>`;}
document.addEventListener('click',handle(async e=>{const nav=e.target.closest('[data-view]');if(nav)await navigate(nav.dataset.view);const close=e.target.closest('[data-close]');if(close)$('#'+close.dataset.close).close();}));
$('#login-form').onsubmit=async e=>{e.preventDefault();try{await api('/api/login',{method:'POST',body:JSON.stringify({password:$('#password').value})});$('#password').value='';await boot()}catch(err){$('#login-error').textContent=err.message}};
$('#logout').onclick=handle(async()=>{if(!dirtyGuard())return;await api('/api/logout',{method:'POST'});presenceActive=false;location.reload()});
$('#upload-file').onchange=()=>{$('#file-name').textContent=$('#upload-file').files[0]?.name||'请选择视频';};
const drop=$('#drop-zone');drop.ondragover=e=>{e.preventDefault();drop.classList.add('over')};drop.ondragleave=()=>drop.classList.remove('over');drop.ondrop=e=>{e.preventDefault();drop.classList.remove('over');if(e.dataTransfer.files.length){$('#upload-file').files=e.dataTransfer.files;$('#upload-file').onchange()}};
$('#upload-form').onsubmit=async e=>{e.preventDefault();const file=$('#upload-file').files[0];if(!file)return;const limit=state.bootstrap.upload_limit_mb*1024**2;if(file.size>limit){toast('超过当前 '+state.bootstrap.upload_limit_mb+' MB 上传限制',true);return}$('#upload-submit').disabled=true;$('#upload-progress').classList.remove('hidden');$('#upload-message').textContent='正在上传…';try{const result=await new Promise((resolve,reject)=>{const xhr=new XMLHttpRequest();xhr.open('PUT','/api/videos/upload?library='+$('#upload-form').dataset.library+'&name='+encodeURIComponent(file.name));xhr.setRequestHeader('X-Studio-Request','1');xhr.setRequestHeader('Content-Type','application/octet-stream');xhr.upload.onprogress=e=>{if(e.lengthComputable){$('#upload-progress').value=100*e.loaded/e.total;if(e.loaded===e.total)$('#upload-message').textContent='上传完成，正在解析原始帧时间戳…'}};xhr.onerror=()=>reject(Error('上传连接中断，请重试'));xhr.onload=()=>{let data;try{data=JSON.parse(xhr.responseText)}catch{reject(Error('上传失败'));return}if(xhr.status>=200&&xhr.status<300)resolve(data);else reject(Error(data.detail||'上传失败'))};xhr.send(file)});$('#upload-dialog').close();$('#upload-file').value='';await load();await navigate('review',result.id);toast('视频已上传，可以开始 AI 初标或手动标注')}catch(err){toast(err.message,true);$('#upload-message').textContent=err.message}finally{$('#upload-submit').disabled=false;}};
$('#job-provider').onchange=providerHint;$('#job-sampling').onchange=()=>{$('#job-fps').disabled=$('#job-sampling').value==='every_frame'};
$('#job-form').oninput=resetPreview;
$('#job-form').onchange=resetPreview;
$('#job-dialog').oncancel=e=>{if($('#job-form').inert)e.preventDefault()};
$('#job-form').onsubmit=handle(submitJob);
window.addEventListener('beforeunload',e=>{if(state.dirty){e.preventDefault();e.returnValue=''}});window.addEventListener('resize',()=>{if(state.view==='review')renderTimeline()});
document.addEventListener('keydown',e=>{if(state.view!=='review'||!state.video||['INPUT','TEXTAREA','SELECT'].includes(document.activeElement.tagName)||$('dialog[open]'))return;if ($('#shell').inert || $('.desk')?.inert || !$('#player') || e.altKey) return;
if (e.ctrlKey || e.metaKey) {
  if (e.code==='KeyZ' || e.code==='KeyY') {
    e.preventDefault();
    if (!e.repeat) $(e.code==='KeyY'||e.shiftKey?'#redo-edit':'#undo-edit').click();
  }
  return;
}
if (e.code === 'KeyU' && !e.repeat) $('#first-gap').click();
if (e.code === 'KeyI') $('#mark-in').click();
if (e.code === 'KeyO') $('#mark-out').click();
if(e.code==='Space' && !e.repeat && !e.target.closest('summary') && (!e.target.closest('button') || e.target.closest('.transport,.range-tools'))){e.preventDefault();$('#toggle-video').click()}if(e.key==='ArrowLeft'){e.preventDefault();stepFrame(-1)}if(e.key==='ArrowRight'){e.preventDefault();stepFrame(1)}});
async function boot(){const session=await api('/api/session');$('#login').classList.toggle('hidden',session.authenticated);$('#shell').classList.toggle('hidden',!session.authenticated);if(!session.authenticated){presenceActive=false;return}presenceActive=true;await heartbeat();await load();const [view,id]=location.hash.slice(1).split('/');await navigate(titleMap[view]?view:'library',id)}
setInterval(async()=>{if(!state.bootstrap||document.hidden)return;try{[state.jobs,state.runtime]=await Promise.all([api('/api/jobs'),api('/api/model-runtime')]);$('#queue-dot').classList.toggle('live',state.jobs.some(j=>['queued','running'].includes(j.status)));updateRuntimeBadge();if(state.view==='jobs')renderJobs();if(state.view==='settings'&&!document.querySelector('.runtime-policy[open],.model-config[open]'))renderSettings()}catch{/* Foreground actions surface connection errors. */}},5000);
setInterval(()=>heartbeat(),20000);
window.addEventListener('pagehide',()=>heartbeat(false));
window.addEventListener('pageshow',()=>heartbeat());
document.addEventListener('visibilitychange',()=>{if(!document.hidden)heartbeat()});
document.addEventListener('click', event => {
  if (event.target.closest('a[href="#library"]')) {
    event.preventDefault();
    handle(navigate)('library');
  }
  const menu = $('.exports[open]');
  if (menu && !event.target.closest('summary')) menu.open = false;
});
handle(boot)();
