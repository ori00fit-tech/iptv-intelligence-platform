const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const OFFLINE = "Cannot reach the app. Is it still running on the computer, on the same Wi-Fi?";
async function request(p, o){
  let r;
  try{r=await fetch(p,o);}catch{throw {detail:OFFLINE};}
  if(r.status===401)location.replace("/login");
  if(!r.ok)throw await r.json().catch(()=>({detail:`The app answered with error ${r.status}.`}));
  return r;
}
const api = async (p, o) => (await request(p, o)).json();
const why = e => typeof e?.detail==="string" ? e.detail : "Unexpected error. See the log on the computer.";
// Any failed action that has no message of its own still tells the user.
window.addEventListener("unhandledrejection",e=>{if(e.reason?.detail){e.preventDefault();toast(why(e.reason));}});
// Every value placed into innerHTML must go through esc() (or fmt(), which uses it).
const esc = v => String(v ?? "").replace(/[&<>"'`]/g, c => `&#${c.charCodeAt(0)};`);
let STATE = { sources: [], summary: {} };
let activeJob = null, es = null;

function toast(m){const t=$("#toast");t.textContent=m;t.classList.add("show");
  clearTimeout(t._t);t._t=setTimeout(()=>t.classList.remove("show"),Math.max(2800,m.length*75));}
const plain = v => (v===null||v===undefined||v==="")?"—":v;
const fmt = v => esc(plain(v));
const metric = v => v==null ? `<span class="muted sm">UNKNOWN</span>` : esc(v);
const SMOOTH=matchMedia("(prefers-reduced-motion: reduce)").matches?"auto":"smooth";

/* ---------- tabs ---------- */
const TABS=$$(".tab");
function selectTab(t,focus){
  TABS.forEach(x=>{const on=x===t;
    x.classList.toggle("active",on);x.setAttribute("aria-selected",on);x.tabIndex=on?0:-1;});
  $$(".view").forEach(v=>v.classList.add("hidden"));
  $("#view-"+t.dataset.tab).classList.remove("hidden");
  if(focus)t.focus();
  if(t.dataset.tab==="channels"){initChannels();}
  if(t.dataset.tab==="compare"){renderComparePicker();listVersions();loadBestSources();
    fillComparePlaylists();}
}
TABS.forEach(t=>t.onclick=()=>selectTab(t));
// Arrow keys move between tabs, as the WAI-ARIA tabs pattern expects.
$(".tabs").addEventListener("keydown",e=>{
  const i=TABS.indexOf(document.activeElement);if(i<0)return;
  const j=e.key==="ArrowRight"?i+1:e.key==="ArrowLeft"?i-1:e.key==="Home"?0:
    e.key==="End"?TABS.length-1:-1;
  if(j<0)return;e.preventDefault();selectTab(TABS[(j+TABS.length)%TABS.length],true);
});

/* ---------- dashboard ---------- */
const HEAD=$$("#ranking th").map(th=>th.textContent);
function renderSummary(s){
  const cards=[
    ["Sources",fmt(s.sources_total),""],["Scored",fmt(s.sources_scored),"good"],
    ["Incomplete",fmt(s.sources_incomplete),""],["Channels",fmt(s.channels_total),""],
    ...(s.sources_legacy?[["Need retest",fmt(s.sources_legacy),""]]:[]),
    // Only once there is a scored source to name.
    ...[["Best overall",s.best_overall,"accent"],["Fastest startup",s.fastest_startup,"accent"],
        ["Highest bitrate",s.highest_bitrate,"accent"],["Most stable",s.most_stable,"accent"],
        ["Best sports",s.best_sports,""],["Best Arabic",s.best_arabic,""],
        ["Best movies/series",s.best_movies_series,""],
       ].filter(c=>c[1]).map(([k,v,c])=>[k,fmt(v),c]),
  ];
  $("#summaryCards").innerHTML=cards.map(([k,v,c])=>
    `<div class="card"><div class="k">${esc(k)}</div><div class="v ${esc(c)}">${v}</div></div>`).join("");
}
function sortSources(list){
  const key=$("#sortBy").value,q=$("#filterText").value.toLowerCase();
  let out=list.filter(r=>(r.label||"").toLowerCase().includes(q));
  const get=r=>key==="score"?(r.score??-1):key==="channels_total"?(r.channels_total??0)
    :((r.metrics||{})[key]??(key==="avg_startup_s"?1e9:-1));
  const asc=key==="avg_startup_s";
  out.sort((a,b)=>asc?get(a)-get(b):get(b)-get(a));
  return out;
}
function renderTable(){
  const rows=sortSources(STATE.sources),tb=$("#ranking tbody");
  tb.innerHTML=rows.map((r,i)=>{const m=r.metrics||{};
    const score=r.score==null?"<span class='pill INCOMPLETE'>—</span>":`<span class="score">${esc(r.score)}</span>`;
    return `<tr>
      <td>${i+1}</td><td>${esc(r.label)}${(r.notes||[]).map(n=>`<div class="muted sm note">${esc(n)}</div>`).join("")}${
        r.legacy?`<div class="muted sm note">Old score: <s>${fmt(r.legacy.score)}</s></div>`:""}</td>
      <td><span class="pill ${esc(r.status)}">${esc(r.status)}</span></td>
      <td>${score}</td><td>${fmt(r.channels_ok)}/${fmt(r.channels_tested)}</td>
      <td>${metric(m.avg_connect_s)}</td><td>${metric(m.avg_startup_s)}</td>
      <td>${metric(m.avg_bitrate_kbps)}</td><td>${metric(m.avg_resolution_p)}</td>
      <td>${metric(m.avg_rebuffer_pct)}</td><td>${metric(m.avg_playback_errors)}</td>
      <td><button class="linkbtn" data-run="${esc(r.source_id)}">Test</button>
        · <button class="linkbtn" data-chan="${esc(r.source_id)}">Channels</button>
        · <button class="linkbtn" data-hist="${esc(r.source_id)}">History</button>
        · <button class="del" data-del="${esc(r.source_id)}" title="Archive" aria-label="Archive">✕</button></td></tr>`;
  }).join("")||`<tr><td colspan="12" class="muted">No sources yet — use the Import tab.</td></tr>`;
  // On a phone each row becomes a card, so every value carries its column name.
  if(rows.length)$$("tr",tb).forEach(tr=>[...tr.cells].forEach((td,i)=>td.dataset.label=HEAD[i]));
  $$("[data-run]",tb).forEach(b=>b.onclick=()=>startJob(b.dataset.run));
  $$("[data-del]",tb).forEach(b=>b.onclick=()=>delSource(b.dataset.del));
  $$("[data-chan]",tb).forEach(b=>b.onclick=()=>openChannels(b.dataset.chan));
  $$("[data-hist]",tb).forEach(b=>b.onclick=()=>showHistory(b.dataset.hist));
}
/* ---------- health: alerts + monitor status ---------- */
function alertText(a){
  if(a.kind==="quality_drop")return `Quality dropped — now ${fmt(a.recent)}, was ${fmt(a.before)}`;
  if(a.kind==="availability_drop")return `Availability dropped — now ${fmt(a.recent)}, was ${fmt(a.before)}`;
  if(a.kind==="no_result")return `Latest run produced no score (${fmt(a.status)})`;
  return esc(a.kind);
}
const alertSev=k=>k==="no_result"?"info":"warn";
function renderAlerts(d){
  const items=d.sources||[];
  $("#alerts").innerHTML=items.length?`<div class="panel alerts"><div class="panel-head">`+
    `<h2>Alerts</h2><span class="pill INCOMPLETE">${esc(d.count)}</span></div>`+
    items.map(s=>`<div class="alert-src"><b>${esc(s.label)}</b>`+
      s.alerts.map(a=>`<div class="al ${esc(alertSev(a.kind))}">${alertText(a)}</div>`).join("")+
      `</div>`).join("")+`</div>`:"";
}
function renderMonitor(m){
  const el=$("#monitorStatus");
  if(!m||m.enabled===undefined){el.innerHTML="";return;}
  if(!m.enabled){el.innerHTML=`<span class="muted sm">Monitoring off</span>`;return;}
  const due=(m.due||[]).length;
  el.innerHTML=`<span class="pill running">Monitoring on</span> `+
    `<span class="muted sm">every ${fmt(m.interval_minutes)} min · ${esc(due)} due`+
    (m.active_job?` · a run is in progress`:"")+`</span>`;
}
async function loadHealth(){
  try{renderAlerts(await api("/api/alerts"));}catch{$("#alerts").innerHTML="";}
  try{renderMonitor(await api("/api/monitor"));}catch{$("#monitorStatus").innerHTML="";}
}
async function load(){
  const d=await api("/api/dashboard");STATE=d;renderSummary(d.summary);renderTable();fillSourceChoices();
  $("#version").textContent="v"+d.version;
  $("#problems").innerHTML=d.problems.map(p=>`<div class="panel problem">${esc(p)}</div>`).join("");
  loadHealth();
  loadOnline();
  if(d.active_job&&!activeJob){
    const s=d.sources.find(x=>x.source_id===d.active_job.source_id);
    openLive(d.active_job.job_id,(s?s.label:"")+(d.active_job.about?" · "+d.active_job.about:""));
  }
  await loadArchive();
}
async function delSource(sid){
  if(!confirm("Archive this source? Its results are kept and you can restore it."))return;
  await api(`/api/sources/${sid}`,{method:"DELETE"});toast("Archived");load();
}
async function loadArchive(){
  const {sources}=await api("/api/archive");
  $("#archivePanel").classList.toggle("hidden",!sources.length);
  $("#archiveTable tbody").innerHTML=sources.map(s=>
    `<tr><td>${esc(s.label)}</td><td>${esc(s.runs)}</td>
     <td><button class="linkbtn" data-restore="${esc(s.source_id)}">Restore</button>
      · <button class="del" data-purge="${esc(s.source_id)}">Delete permanently</button></td></tr>`).join("");
  $$("[data-restore]").forEach(b=>b.onclick=async()=>{
    await api(`/api/archive/${b.dataset.restore}/restore`,{method:"POST"});load();});
  $$("[data-purge]").forEach(b=>b.onclick=async()=>{
    if(!confirm("Permanently delete this source, its channels and ALL its results? This cannot be undone."))return;
    await api(`/api/archive/${b.dataset.purge}`,{method:"DELETE"});load();});
}
async function showHistory(sid){
  const src=STATE.sources.find(s=>s.source_id===sid);
  const {runs,total}=await api(`/api/sources/${sid}/history`);
  $("#historyTitle").textContent="History — "+(src?src.label:sid)+
    (total>runs.length?` (latest ${runs.length} of ${total})`:` (${total})`);
  $("#histTable tbody").innerHTML=runs.map(r=>
    `<tr><td><button class="linkbtn" data-rid="${esc(r.id)}">${
        esc(new Date(r.created_at*1000).toLocaleString())}</button></td>
     <td>${r.about?`<div class="muted sm">${esc(r.about)}</div>`:""}${r.trust==="TRUSTED"?`<span class="pill ${esc(r.status)}">${esc(r.status)}</span>`
        :`<span class="pill LEGACY_UNTRUSTED">LEGACY_UNTRUSTED</span>`}</td>
     <td>${r.trust==="TRUSTED"?fmt(r.score):`<s class="muted">${fmt(r.score)}</s>`}</td></tr>`).join("")
    ||`<tr><td colspan="3" class="muted">No runs yet.</td></tr>`;
  $("#runDetail").classList.add("hidden");$("#srcTrend").innerHTML="";$("#srcSummary").innerHTML="";
  api(`/api/sources/${sid}/trend`).then(d=>{
    if($("#histTable").dataset.sid===sid&&d.tests_total)$("#srcTrend").innerHTML=trendHtml(d);});
  api(`/api/sources/${sid}/summary`).then(s=>{
    if($("#histTable").dataset.sid===sid&&s.runs)$("#srcSummary").innerHTML=summaryHtml(s);}).catch(()=>{});
  $("#histTable").dataset.sid=sid;
  $$("#histTable [data-rid]").forEach(b=>b.onclick=()=>showRun(sid,b.dataset.rid));
  $("#historyPanel").classList.remove("hidden");
  $("#historyPanel").scrollIntoView({behavior:SMOOTH});
}
const DAYPART={night:"Night 0–6",morning:"Morning 6–12",afternoon:"Afternoon 12–18",evening:"Evening 18–24"};
function summaryHtml(s){
  const sc=s.score||{};
  const avail=s.availability==null?"—":Math.round(s.availability*100)+"%";
  const t=s.trend,dir=!t?"":t.direction>0?"▲ ":t.direction<0?"▼ ":"■ ";
  const trend=t?` · trend ${dir}<span class="muted sm">now ${fmt(t.recent)}, was ${fmt(t.before)}</span>`:"";
  const cell=(k,v)=>`<span><span class="muted sm">${esc(k)}</span> <b>${v}</b></span>`;
  return `<div class="summarybox">`+
    cell("runs",fmt(s.runs))+cell("availability",avail)+cell("latest",fmt(sc.latest))+
    cell("best",fmt(sc.best))+cell("worst",fmt(sc.worst))+cell("avg",fmt(sc.average))+
    `<span class="muted sm">over ${fmt(s.span_days)} days${trend}</span></div>`;
}
function trendHtml(d){
  const line=(c,good,bad,same,unit)=>c===null?"":`<div>${c.direction===0?"":c.direction>0===(unit==="")?"▲ ":"▼ "}<b>${
    c.direction===0?same:c.direction>0?good:bad}</b> <span class="muted sm">last 7 days ${esc(c.recent)}${unit}, before ${
    esc(c.before)}${unit}</span></div>`;
  const weak=d.hours.filter(h=>h.weak).map(h=>DAYPART[h.part]);
  return `<div class="trendbox">`+
    (d.quality||d.startup?line(d.quality,"Better than before","Worse than before","No clear change in quality","")+
      line(d.startup,"Starts slower than before","Starts faster than before","No clear change in startup"," s")
      :`<div class="muted sm">Too few tests for a comparison. It needs tests at 4 separate times in the last
        7 days, and at 4 before that.</div>`)+
    (weak.length?`<div>▼ <b>Weaker: ${esc(weak.join(", "))}</b></div>`:"")+
    `<table class="hours">${d.hours.map(h=>`<tr${h.weak?' class="warn"':""}><td>${esc(DAYPART[h.part])}</td>
      <td>${h.average==null?"—":esc(h.average)}</td><td class="muted sm">${esc(h.times)}×${
      h.enough?"":" · too few"}</td></tr>`).join("")}</table>`+
    d.tests.map(t=>`<div class="sm">${esc(new Date(t.at*1000).toLocaleString())} · <b>${t.score==null?"not fully measured":esc(t.score)}</b>${
      t.time_to_first_frame_s==null?"":` · ${esc(t.time_to_first_frame_s)} s`}${
      t.error&&!t.played?`<div class="reason">${esc(t.error)}</div>`:""}</div>`).join("")+
    (d.tests_total>d.tests.length&&d.tests.length?`<div class="muted sm">Latest ${esc(d.tests.length)} of ${esc(d.tests_total)}</div>`:"")+
    `</div>`;
}
async function showRun(sid,rid){
  const run=await api(`/api/sources/${sid}/history/${rid}`);
  const legacy=run.trust!=="TRUSTED";
  const num=(v,unit)=>v==null?"UNKNOWN":esc(v)+unit;
  $("#runDetail").innerHTML=`<h3>Channels tested · ${esc(new Date(run.created_at*1000).toLocaleString())}</h3>`+
    (legacy?`<p class="hint warn">Measured by v0.2.0. These numbers are not reliable.</p>`:"")+
    run.notes.map(n=>`<p class="hint">${esc(n)}</p>`).join("")+
    (run.channels.map(c=>`<div class="chan"><div><b>${fmt(c.name)}</b>
        <span class="pill ${legacy?"LEGACY_UNTRUSTED":esc(c.status)}">${esc(c.status)}</span></div>
      ${c.status==="TEST_FAILED"||c.status==="NOT_TESTED"?"":`<div class="muted sm">Startup ${num(c.time_to_first_frame_s," s")} · ${num(c.avg_bitrate_kbps," kbps")} ·
        ${num(c.height,"p")} · Stalled ${c.rebuffer_ratio==null?"UNKNOWN":(c.rebuffer_ratio*100).toFixed(1)+"%"}</div>`}
      ${c.error?`<div class="reason">${esc(c.error)}</div>`:""}</div>`).join("")
      ||`<p class="hint">No channel details were stored.</p>`);
  $("#runDetail").classList.remove("hidden");
  $("#runDetail").scrollIntoView({behavior:SMOOTH});
}
$("#histClose").onclick=()=>$("#historyPanel").classList.add("hidden");

/* ---------- channels: what is listed is what gets tested ---------- */
const PAGE=50,GROUP={sports:"Sports",movies_series:"Movies/series",arabic:"Arabic"};
let CH={sid:null,seq:0,total:0,shown:0};
function chSelection(){
  const [key,...rest]=$("#chWhat").value.split(":"),value=rest.join(":"),s={};
  if(key==="group")s.group=value;
  if(key==="category")s.category=value;
  if(key==="favorites")s.favorites=true;
  if($("#chSearch").value.trim())s.search=$("#chSearch").value.trim();
  if($("#chUntried").checked)s.untried=true;
  return s;
}
function openChannels(sid){
  const src=STATE.sources.find(s=>s.source_id===sid);
  CH={...CH,sid};
  $("#chTitle").textContent="Channels — "+(src?src.label:sid);
  $("#chWhat").innerHTML="";$("#chSearch").value="";$("#chUntried").checked=false;
  $("#channelsPanel").classList.remove("hidden");
  listChannels().then(()=>$("#channelsPanel").scrollIntoView({behavior:SMOOTH}));
}
function quality(q){
  const head=q.score==null?`<span class="pill INCOMPLETE">No score</span> ${esc(q.why)}`
    :`<span class="score">${esc(q.score)}</span> <span class="pill conf-${esc(q.confidence)}">${
      esc(q.confidence)} confidence</span> ${esc(q.tests)} tests`;
  const facts=[q.play_ratio!=null&&`played ${Math.round(q.play_ratio*100)}%`,
    q.startup_s!=null&&`starts in ${q.startup_s} s`,q.height!=null&&`${q.height}p`,
    q.bitrate_kbps!=null&&`${q.bitrate_kbps} kbps`,
    q.stalled_ratio!=null&&`stalled ${(q.stalled_ratio*100).toFixed(1)}%`,
    q.last_tested&&`last ${new Date(q.last_tested*1000).toLocaleDateString()}`].filter(Boolean);
  return `<div class="sm">${head}</div><div class="muted sm">${esc(facts.join(" · "))}</div>`;
}
async function listChannels(more=false){
  const seq=++CH.seq,sid=CH.sid,offset=more?CH.shown:0;
  const d=await api(`/api/sources/${sid}/channels?`+
    new URLSearchParams({...chSelection(),limit:PAGE,offset,
      sort:$("#chBest").checked?"score":"playlist"}));
  if(seq!==CH.seq)return;                 // a newer choice was made meanwhile
  const c=d.choices,what=$("#chWhat"),before=what.value||"all";
  what.innerHTML=[["all","All channels",c.all],["favorites","★ Favorites",c.favorites],
    ...Object.entries(c.groups).map(([g,n])=>["group:"+g,"Kind: "+GROUP[g],n]),
    ...Object.entries(c.categories).map(([k,n])=>["category:"+k,k,n]),
  ].map(([v,t,n])=>`<option value="${esc(v)}">${esc(t)} (${esc(n)})</option>`).join("");
  if([...what.options].some(o=>o.value===before))what.value=before;
  CH.total=d.total;CH.shown=offset+d.channels.length;
  const html=d.channels.map(ch=>`<div class="pickrow">
      <button class="star${ch.favorite?" on":""}" data-star="${esc(ch.id)}" aria-pressed="${ch.favorite}"
        aria-label="Favorite">${ch.favorite?"★":"☆"}</button>
      <div><b>${fmt(ch.name)}</b><div class="muted sm">${fmt(ch.category)}</div>
        ${ch.tried?quality(ch.quality)+`<button class="linkbtn sm" data-trend="${esc(ch.id)}">Over time</button>`:""}
        <div class="trend hidden"></div></div>
      <button class="linkbtn" data-one="${esc(ch.id)}">Test</button></div>`).join("");
  if(more)$("#chList").insertAdjacentHTML("beforeend",html);
  else $("#chList").innerHTML=html||`<p class="hint">No channel matches this choice.</p>`;
  $("#chMore").classList.toggle("hidden",CH.shown>=CH.total);
  chCount();
}
function chCount(){
  const n=Math.min(parseInt($("#sampleSize").value)||CH.total,CH.total);
  $("#chTest").textContent=`Test ${n} of ${CH.total}`;$("#chTest").disabled=!CH.total;
}
$("#chList").onclick=async e=>{
  const one=e.target.closest("[data-one]"),star=e.target.closest("[data-star]");
  const over=e.target.closest("[data-trend]");
  if(over){
    const box=$(".trend",over.parentElement);
    if(!box.classList.toggle("hidden"))
      box.innerHTML=trendHtml(await api(`/api/sources/${CH.sid}/channels/${over.dataset.trend}/trend`));
    return;
  }
  if(one)return startJob(CH.sid,{channel_id:Number(one.dataset.one)});
  if(!star)return;
  const on=star.getAttribute("aria-pressed")!=="true";
  await api(`/api/sources/${CH.sid}/channels/${star.dataset.star}/favorite`,{method:"PUT",
    headers:{"Content-Type":"application/json"},body:JSON.stringify({on})});
  star.setAttribute("aria-pressed",on);star.classList.toggle("on",on);star.textContent=on?"★":"☆";
  const o=[...$("#chWhat").options].find(o=>o.value==="favorites");
  o.textContent=o.textContent.replace(/\d+/,n=>Number(n)+(on?1:-1));
};
$("#chTest").onclick=()=>startJob(CH.sid,chSelection());
$("#chMore").onclick=()=>listChannels(true);
$("#chWhat").onchange=$("#chUntried").onchange=$("#chBest").onchange=()=>listChannels();
$("#chSearch").oninput=()=>{clearTimeout(CH.t);CH.t=setTimeout(()=>listChannels(),250);};
$("#sampleSize").addEventListener("input",chCount);
$("#chClose").onclick=()=>{CH.sid=null;$("#channelsPanel").classList.add("hidden");};

/* ---------- versions of one channel, over all sources ---------- */
let QUEUE=[];                             // tests to start one after the other
let VER={seq:0,shown:0,groups:[]};
async function listVersions(more=false){
  const seq=++VER.seq,offset=more?VER.shown:0;
  const d=await api("/api/versions?"+new URLSearchParams(
    {search:$("#verSearch").value.trim(),show:$("#verShow").value,offset}));
  if(seq!==VER.seq)return;
  VER.groups=more?VER.groups.concat(d.groups):d.groups;VER.shown=VER.groups.length;
  const place=v=>`<span class="muted sm">${esc(v.source)}</span>`;
  $("#verList").innerHTML=VER.groups.map((g,i)=>`<div class="ver">
    <div class="ver-head"><h3>${esc(g.name)}</h3>
      <button class="btn sm ghost" data-testall="${i}">Test all ${esc(g.versions.length)}</button></div>
    ${g.versions.map((v,j)=>`<div class="pickrow"><div>
        ${j===0&&g.verdict?`<span class="pill conf-high">BEST</span> `:""}<b>${esc(v.name)}</b> ${place(v)}
        ${j===0&&g.verdict?`<div class="sm">${esc(g.verdict)}</div>`:""}${quality(v.quality)}</div>
      ${g.versions.length>1?`<button class="linkbtn" data-apart="${i}:${j}">Not this channel</button>`:""}</div>`).join("")}
    ${g.similar.map((s,j)=>`<div class="ask"><div>Is this the same channel?
        ${s.names.map(n=>`<div><b>${esc(n.name)}</b> ${place(n)}</div>`).join("")}
        ${s.count>s.names.length?`<div class="muted sm">and ${esc(s.count-s.names.length)} more</div>`:""}</div>
      <button class="btn sm" data-answer="${i}:similar:${j}:1">Same</button>
      <button class="btn sm ghost" data-answer="${i}:similar:${j}:0">Different</button></div>`).join("")}
    ${g.taken_out.map((v,j)=>`<div class="ask"><div class="muted sm">Taken out: ${esc(v.name)} · ${esc(v.source)}</div>
      <button class="linkbtn" data-back="${i}:${j}">Put back</button></div>`).join("")}
    ${g.answers.map((a,j)=>`<div class="ask"><div class="muted sm">You said: ${a.pair.map(p=>
        `“${esc(p.replace(/^(.*?)\|(.*)$/,(_,c,n)=>c?`${n} (${c.toUpperCase()})`:n))}”`).join(a.same?" = ":" ≠ ")}</div>
      <button class="linkbtn" data-answer="${i}:answers:${j}:">Undo</button></div>`).join("")}
  </div>`).join("")||`<p class="hint">Nothing to compare here. This needs a channel that is in
    several sources, or several times in one.</p>`;
  $("#verMore").classList.toggle("hidden",VER.shown>=d.total);
}
$("#verList").onclick=async e=>{
  const b=e.target.closest("button");if(!b)return;
  const put=(path,body)=>api(path,{method:"PUT",headers:{"Content-Type":"application/json"},
    body:JSON.stringify(body)});
  const apart=(v,on)=>put(`/api/sources/${v.source_id}/channels/${v.id}/separate`,{on});
  if(b.dataset.testall!==undefined){
    if(activeJob)return toast("A benchmark is already running.");
    QUEUE=VER.groups[b.dataset.testall].versions.map(v=>({sid:v.source_id,select:{channel_id:v.id}}));
    const first=QUEUE.shift();return startJob(first.sid,first.select);
  }
  if(b.dataset.apart){const [i,j]=b.dataset.apart.split(":");await apart(VER.groups[i].versions[j],true);}
  if(b.dataset.back){const [i,j]=b.dataset.back.split(":");await apart(VER.groups[i].taken_out[j],false);}
  if(b.dataset.answer){const [i,list,j,same]=b.dataset.answer.split(":");
    await put("/api/versions/answer",{pair:VER.groups[i][list][j].pair,same:same===""?null:same==="1"});}
  await listVersions();
};
$("#verMore").onclick=()=>listVersions(true);
$("#verShow").onchange=()=>listVersions();
$("#verSearch").oninput=()=>{clearTimeout(VER.t);VER.t=setTimeout(()=>listVersions(),250);};

/* ---------- live benchmark job (SSE) ---------- */
function startJob(sid,select=null){
  if(activeJob){toast("A benchmark is already running.");return;}
  const sample=parseInt($("#sampleSize").value)||null;
  const src=STATE.sources.find(s=>s.source_id===sid);
  api(`/api/sources/${sid}/benchmark`,{method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({sample_size:sample,select})})
    .then(job=>openLive(job.job_id,(src?src.label:sid)+(job.about?" · "+job.about:"")))
    .catch(e=>{QUEUE=[];load();toast("Could not start. "+why(e));});
}
function openLive(jid,label){
  if(activeJob===jid)return;              // already followed since a refresh
  activeJob=jid;
  const p=$("#livePanel");clearTimeout(p._t);p.classList.remove("hidden");
  $("#liveLabel").textContent="Benchmark · "+label;
  $("#liveLog").innerHTML="";$("#liveBar").style.width="0%";
  setLiveStatus("running");$("#liveCount").textContent="0 / 0";$("#liveNow").textContent="";
  es=new EventSource(`/api/jobs/${jid}/events`);
  es.onmessage=ev=>handleEvent(JSON.parse(ev.data));
  // A phone that slept reconnects by itself, and the app replays from the start.
  es.onopen=()=>{$("#liveLog").innerHTML="";};
  es.onerror=()=>{
    if(es&&es.readyState===EventSource.CLOSED){toast("Live progress was lost.");closeLive();}
    else $("#liveNow").textContent="Reconnecting…";
  };
}
function setLiveStatus(s){const el=$("#liveStatus");el.textContent=s;el.className="pill "+s;
  $("#pauseBtn").classList.toggle("hidden",s!=="running");
  $("#resumeBtn").classList.toggle("hidden",s!=="paused");
  $("#cancelBtn").classList.toggle("hidden",s!=="running"&&s!=="paused");}
function handleEvent(ev){
  const log=$("#liveLog");
  if(ev.type==="job_start"){$("#liveCount").textContent=`0 / ${ev.total}`;}
  else if(ev.type==="channel_start"){$("#liveNow").textContent="▶ "+ev.name;}
  else if(ev.type==="channel_done"){
    const pct=ev.total?Math.round(ev.done/ev.total*100):0;
    $("#liveBar").style.width=pct+"%";
    $("#liveCount").textContent=`${ev.done} / ${ev.total}`;
    const r=ev.result||{},ok=ev.status==="STREAM_TESTED";
    const line=document.createElement("div");
    line.className=ok?"ok":(ev.status==="SOURCE_REACHABLE"?"":"fail");
    line.textContent=`${ok?"✓":ev.status==="SOURCE_REACHABLE"?"~":"✕"} ${ev.name} · `+
      `${plain(r.height&&r.height+"p")} · ${plain(r.avg_bitrate_kbps&&r.avg_bitrate_kbps+"k")} · `+
      `${plain(r.time_to_first_frame_s&&r.time_to_first_frame_s+"s")}`+
      (r.rebuffer_ratio==null?"":` · stalled ${(r.rebuffer_ratio*100).toFixed(1)}%`)+
      (r.repeats_done?` · ${r.repeats_ok}/${r.repeats_done} plays`:"");
    if(r.error&&!ok){const w=document.createElement("div");w.className="reason";
      w.textContent=r.error;line.append(w);}
    log.prepend(line);
  }
  else if(ev.type==="job_paused"){setLiveStatus("paused");}
  else if(ev.type==="job_resumed"){setLiveStatus("running");}
  else if(ev.type==="job_done"||ev.type==="job_cancelled"){
    setLiveStatus(ev.type==="job_done"?"completed":"cancelled");
    $("#liveNow").textContent=ev.score!=null?("score "+ev.score):"";
    toast(ev.type==="job_done"?ev.score==null?"Done · not enough data for a score":`Done · score ${ev.score}`:"Cancelled");
  }
  else if(ev.type==="__end__"){closeLive();}
}
function closeLive(){
  if(es){es.close();es=null;}activeJob=null;
  const next=QUEUE.shift();
  if(next)return startJob(next.sid,next.select);   // refresh later: it would disturb this test
  load();if(CH.sid)listChannels();
  if(!$("#view-compare").classList.contains("hidden"))listVersions();
  $("#livePanel")._t=setTimeout(()=>$("#livePanel").classList.add("hidden"),2500);
}
const ctrl=(a)=>{if(!activeJob)return;
  api(`/api/jobs/${activeJob}/${a}`,{method:"POST"}).catch(e=>toast(why(e)));};
$("#pauseBtn").onclick=()=>ctrl("pause");
$("#resumeBtn").onclick=()=>ctrl("resume");
$("#cancelBtn").onclick=()=>{QUEUE=[];ctrl("cancel");};

/* ---------- import forms ---------- */
// "New source", or an existing one that gets a newer playlist and keeps its history.
function fillSourceChoices(){
  $$("select[data-sources]").forEach(sel=>{
    const before=sel.value;
    sel.innerHTML=`<option value="">New source</option>`+STATE.sources.map(s=>
      `<option value="${esc(s.source_id)}">Update: ${esc(s.label)}</option>`).join("");
    if(STATE.sources.some(s=>s.source_id===before))sel.value=before;
    sel.onchange=()=>{
      const box=$("[data-new]",sel.form);box.classList.toggle("hidden",!!sel.value);
      $("input",box).required=!sel.value;
    };
    sel.onchange();
  });
}
async function importInto(form,path){
  const fd=new FormData(form);
  let r;
  try{r=await api(path,{method:"POST",body:fd});}
  catch(e){
    if(!e.needs_confirmation)throw e;
    if(!confirm(e.detail+"\n\nReplace the playlist anyway? Channels that are gone are hidden, and all results are kept."))return;
    fd.set("confirm","true");r=await api(path,{method:"POST",body:fd});
  }
  const u=r.updated;
  toast(u?`Updated: ${u.kept} kept, ${u.added} new, ${u.removed} gone`
    :`Imported ${r.channels_total} channels (${r.duplicates_removed} duplicates removed)`);
  form.reset();await load();gotoDashboard();
}
$("#importForm").onsubmit=e=>{e.preventDefault();
  const fd=new FormData(e.target);
  if(!fd.get("playlist_text")&&!(fd.get("file")&&fd.get("file").name))
    return toast("Paste a playlist or choose a file.");
  busy(e.target,()=>importInto(e.target,"/api/sources/import"));
};
$("#urlForm").onsubmit=e=>{e.preventDefault();
  busy(e.target,()=>importInto(e.target,"/api/sources/import_url"));
};
$("#streamForm").onsubmit=e=>{e.preventDefault();
  busy(e.target,()=>importInto(e.target,"/api/sources/import_stream"));
};
$("#invForm").onsubmit=async e=>{e.preventDefault();
  const fd=new FormData(e.target);
  try{const res=await api("/api/inventory",{method:"POST",body:fd});
    const out=$("#invOut");out.classList.remove("hidden");
    const geo=[res.countries?.length?`Countries: ${res.countries.join(", ")}`:"",
               res.timezones?.length?`Timezones: ${res.timezones.join(", ")}`:""]
              .filter(Boolean).join("  ·  ");
    out.textContent=`Records: ${res.total_records}  ·  Distinct portals: ${res.distinct_portals}`+
      ` (single: ${res.single_portal})\nActive: ${res.active}  ·  Expired: ${res.expired}`+
      `  ·  Unknown: ${res.expiry_unknown}`+(geo?`\n${geo}`:"")+`\n\n`+
      res.records.map(r=>`#${String(r.index).padStart(2)}  ${r.mac_masked}  `+
        `${r.expired===null?"?":r.expired?"EXPIRED":"active"}  ${r.expiry_raw||""}`+
        `${r.country?`  ·  ${r.country}`:""}${r.timezone?`  ·  ${r.timezone}`:""}`).join("\n")+
      `\n\n${res.note}`;
  }catch(err){toast(why(err));}
};

/* ---------- portal health check (online, read-only) ---------- */
const HEALTH_LABEL={reachable:"Reachable",auth_required:"Auth required",
  access_denied:"Access denied",service_error:"Service error",
  unreachable:"Unreachable",unknown:"Unknown"};
const HEALTH_SEV={reachable:"good",auth_required:"warn",access_denied:"warn",
  service_error:"bad",unreachable:"bad",unknown:"muted"};
function healthRow(d){
  const row=(k,v)=>v==null||v===""?"":
    `<span><span class="muted sm">${esc(k)}</span> <b>${esc(v)}</b></span>`;
  const tls=d.tls_ok==null?"":(d.tls_ok?"valid":"FAILED"+(d.tls_error?` (${d.tls_error})`:""));
  return `<div class="health-item">`+
    `<div class="health-head"><span class="hbadge ${esc(HEALTH_SEV[d.classification]||"muted")}">`+
      `${esc(HEALTH_LABEL[d.classification]||d.classification)}</span>`+
      `<span class="muted sm">${esc(d.url)}</span></div>`+
    `<div class="muted sm hreason">${esc(d.reason)}</div>`+
    `<div class="health-grid">`+
      row("HTTP status",d.http_status)+
      row("Latency",d.latency_ms!=null?d.latency_ms+" ms":null)+
      row("DNS",d.dns_ok?`${d.addresses} addr, ${d.dns_ms} ms`:(d.dns_ok===false?"failed":null))+
      row("TCP",d.tcp_ms!=null?d.tcp_ms+" ms":null)+
      row("TLS",tls)+
    `</div>`+
    (d.redirects&&d.redirects.length
      ?`<div class="muted sm">Redirects: ${d.redirects.map(esc).join(" → ")}</div>`:"")+
    `</div>`;
}
function renderHealth(d){
  const out=$("#healthOut");out.classList.remove("hidden");
  const summary=d.total>1
    ? `<div class="health-summary"><b>${esc(d.total)} checked</b> · `+
      Object.entries(d.counts).map(([k,v])=>
        `<span class="hbadge ${esc(HEALTH_SEV[k]||"muted")}">${esc(HEALTH_LABEL[k]||k)} ${esc(v)}</span>`
      ).join(" ")+`</div>`
    : "";
  out.innerHTML=summary+d.results.map(healthRow).join("");
}
$("#healthForm").onsubmit=e=>{e.preventDefault();
  busy(e.target,async()=>{
    try{renderHealth(await api("/api/portal/health/batch",{method:"POST",body:new FormData(e.target)}));}
    catch(err){
      const out=$("#healthOut");out.classList.remove("hidden");
      out.innerHTML=`<div class="muted sm">${esc(why(err))}</div>`;
    }
  });
};
async function loadOnline(){
  try{const o=await api("/api/online");
    if(!o.enabled){
      $("#healthHint").innerHTML='Online features are <b>disabled</b>. Set '+
        '<code>online.enabled: true</code> in config.yaml, then restart, to use this.';
      $("#healthForm").querySelector("button").disabled=true;
    }
  }catch{/* health panel stays usable; the endpoint reports the real state */}
}

/* ---------- channel intelligence ---------- */
const AV_LABEL={AVAILABLE:"Available",UNAVAILABLE:"Unavailable",AUTH_REQUIRED:"Auth required",
  TIMEOUT:"Timeout",UNKNOWN:"Unknown"};
const AV_SEV={AVAILABLE:"good",UNAVAILABLE:"bad",AUTH_REQUIRED:"warn",TIMEOUT:"bad",UNKNOWN:"muted"};
const CI={sid:null,channels:[],status:{},page:0,size:50,job:null,es:null,ct:{enabled:false}};

function initChannels(){
  const sel=$("#ciSource");const before=sel.value||CI.sid||"";
  sel.innerHTML=STATE.sources.map(s=>
    `<option value="${esc(s.source_id)}">${esc(s.label)}</option>`).join("")
    ||`<option value="">No sources imported yet</option>`;
  if(STATE.sources.some(s=>s.source_id===before))sel.value=before;
  sel.onchange=()=>{CI.sid=sel.value;CI.status={};CI.page=0;loadCI();};
  loadChannelTestGate();
  CI.sid=sel.value||null;
  if(CI.sid)loadCI();
}
async function loadChannelTestGate(){
  try{CI.ct=await api("/api/channel-test");
    const off=!CI.ct.enabled;
    $("#ciRun").disabled=off;
    $("#ciTestHint").innerHTML=off
      ?'Availability testing is <b>disabled</b>. Set <code>channel_test.enabled: true</code> '
       +'in config.yaml, then restart, to use it.'
      :`Controlled, bounded test (concurrency ${esc(CI.ct.max_concurrency)}, up to `
       +`${esc(CI.ct.max_urls)} URLs, never continuous). `
       +(CI.ct.ffprobe&&CI.ct.verify_media?'Media is confirmed with ffprobe — ':'ffprobe media check off — ')
       +'an HTTP success alone is not proof a channel plays. No portal/MAC login, no decryption.';
  }catch{/* endpoint reports the real state */}
}
async function loadCI(){
  if(!CI.sid)return;
  let intel,list;
  try{[intel,list]=await Promise.all([
    api(`/api/sources/${CI.sid}/intelligence`),
    api(`/api/sources/${CI.sid}/channels`)]);
  }catch(e){return toast(why(e));}
  CI.channels=list.channels||[];
  renderCIStats(intel);renderCIDist(intel);
  const cats=Object.keys(intel.categories||{});
  $("#ciCategory").innerHTML='<option value="">All categories</option>'+
    cats.map(c=>`<option value="${esc(c)}">${esc(c)} (${esc(intel.categories[c])})</option>`).join("");
  renderCITable();
}
function renderCIStats(d){
  const avail=CI.lastCounts||{};
  const tested=Object.values(avail).reduce((a,b)=>a+b,0);
  const cards=[
    ["Channels",fmt(d.total),""],["Distinct names",fmt(d.distinct_names),""],
    ["Duplicates",fmt(d.duplicate_channels),d.duplicate_channels?"warn":""],
    ["No logo",fmt(d.without_logo),d.without_logo?"warn":""],
    ["No metadata",fmt(d.without_metadata),d.without_metadata?"warn":""],
    ...(tested?[
      ["Available",fmt(avail.AVAILABLE||0),"accent"],
      ["Unavailable",fmt(avail.UNAVAILABLE||0),"bad"],
      ["Auth req.",fmt(avail.AUTH_REQUIRED||0),"warn"],
      ["Timeout",fmt(avail.TIMEOUT||0),""],
      ["Unknown",fmt(avail.UNKNOWN||0),""]]:[]),
  ];
  $("#ciStats").innerHTML=cards.map(([k,v,c])=>
    `<div class="card"><div class="k">${esc(k)}</div><div class="v ${esc(c)}">${v}</div></div>`).join("");
  $("#ciTotal").textContent=(CI.lastTestedAt?`last tested ${new Date(CI.lastTestedAt*1000).toLocaleString()}`:"");
}
function renderCIDist(d){
  const block=(title,obj)=>{const e=Object.entries(obj||{}).slice(0,8);
    return e.length?`<div class="ci-block"><h3>${esc(title)}</h3>`+
      e.map(([k,v])=>`<div><span class="muted sm">${esc(k)}</span> <b>${esc(v)}</b></div>`).join("")
      +`</div>`:"";};
  $("#ciDist").innerHTML=block("Categories",d.categories)+block("Groups",d.groups)+
    block("Countries",d.countries)+block("Languages",d.languages)+
    (d.top_duplicates&&d.top_duplicates.length
      ?`<div class="ci-block"><h3>Top duplicates</h3>`+d.top_duplicates.slice(0,8).map(t=>
        `<div><span class="muted sm">${esc(t.name)}</span> <b>×${esc(t.count)}</b></div>`).join("")+`</div>`:"");
}
function ciFiltered(){
  const q=$("#ciSearch").value.trim().toLowerCase();
  const cat=$("#ciCategory").value, st=$("#ciStatus").value, sort=$("#ciSort").value;
  let rows=CI.channels.filter(c=>{
    if(q&&!(c.name||"").toLowerCase().includes(q))return false;
    if(cat&&c.category!==cat)return false;
    if(st){const s=CI.status[c.id];
      if(st==="__untested"){if(s)return false;}else if(s!==st)return false;}
    return true;});
  rows.sort((a,b)=>sort==="category"?(a.category||"").localeCompare(b.category||"")
    :sort==="status"?(CI.status[a.id]||"~").localeCompare(CI.status[b.id]||"~")
    :(a.name||"").localeCompare(b.name||""));
  return rows;
}
function renderCITable(){
  const rows=ciFiltered();
  const pages=Math.max(1,Math.ceil(rows.length/CI.size));
  CI.page=Math.min(CI.page,pages-1);
  const page=rows.slice(CI.page*CI.size,(CI.page+1)*CI.size);
  $("#ciTable tbody").innerHTML=page.map(c=>{
    const s=CI.status[c.id];
    const badge=s?`<span class="hbadge ${AV_SEV[s]||"muted"}">${esc(AV_LABEL[s]||s)}</span>`
      :`<span class="muted sm">not tested</span>`;
    return `<tr><td>${fmt(c.name)}</td><td>${fmt(c.category)}</td><td>${fmt(c.group_title)}</td>`+
      `<td>${c.logo?'<span class="ok">✓</span>':'<span class="muted">—</span>'}</td>`+
      `<td>${badge}</td></tr>`;}).join("")
    ||`<tr><td colspan="5" class="muted sm">No channels match.</td></tr>`;
  $("#ciPage").textContent=`${rows.length} channels · page ${CI.page+1} / ${pages}`;
  $("#ciPrev").disabled=CI.page<=0;$("#ciNext").disabled=CI.page>=pages-1;
}
["ciSearch","ciCategory","ciStatus","ciSort"].forEach(id=>{
  const el=$("#"+id);el.oninput=el.onchange=()=>{CI.page=0;renderCITable();};});
$("#ciPrev").onclick=()=>{if(CI.page>0){CI.page--;renderCITable();}};
$("#ciNext").onclick=()=>{CI.page++;renderCITable();};

// Exports carry channel metadata and availability only — never the stream URL,
// so no credential can leave in a report.
function ciExportRows(){
  return ciFiltered().map(c=>({name:c.name||"",category:c.category||"",
    group:c.group_title||"",has_logo:!!c.logo,tvg_id:c.tvg_id||"",
    availability:CI.status[c.id]||"NOT_TESTED"}));
}
function download(name,type,text){
  const a=document.createElement("a");
  a.href=URL.createObjectURL(new Blob([text],{type}));a.download=name;
  document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(a.href),4000);
}
$("#ciCsv").onclick=()=>{
  const rows=ciExportRows();if(!rows.length)return toast("No channels to export.");
  const cols=Object.keys(rows[0]);
  const cell=v=>{const s=String(v);return /[",\n]/.test(s)?'"'+s.replace(/"/g,'""')+'"':s;};
  const csv=[cols.join(","),...rows.map(r=>cols.map(c=>cell(r[c])).join(","))].join("\n");
  download("channels.csv","text/csv",csv);
};
$("#ciJson").onclick=()=>{
  const rows=ciExportRows();if(!rows.length)return toast("No channels to export.");
  download("channels.json","application/json",JSON.stringify(rows,null,2));
};

$("#ciRun").onclick=async()=>{
  if(!CI.sid)return toast("Pick a source first.");
  if(CI.job)return toast("A test is already running.");
  try{const job=await api(`/api/sources/${CI.sid}/availability`,{method:"POST"});
    openAvailability(job.job_id);
  }catch(e){toast(why(e));}
};
$("#ciCancel").onclick=()=>{if(CI.job)api(`/api/avjobs/${CI.job}/cancel`,{method:"POST"}).catch(()=>{});};
function openAvailability(jid){
  CI.job=jid;CI.status={};CI.lastCounts=null;
  $("#ciBarWrap").classList.remove("hidden");$("#ciBar").style.width="0%";
  $("#ciRun").classList.add("hidden");$("#ciCancel").classList.remove("hidden");
  $("#ciCount").textContent="0 / ?";$("#ciNow").textContent="";
  CI.es=new EventSource(`/api/avjobs/${jid}/events`);
  CI.es.onmessage=ev=>handleAvEvent(JSON.parse(ev.data));
  CI.es.onopen=()=>{};
  CI.es.onerror=()=>{if(CI.es&&CI.es.readyState===EventSource.CLOSED){toast("Live progress was lost.");closeAvailability();}
    else $("#ciNow").textContent="Reconnecting…";};
}
function handleAvEvent(ev){
  if(ev.type==="tested"){
    CI.status[ev.channel_id]=ev.status;
    const pct=ev.total?Math.round(ev.done/ev.total*100):0;
    $("#ciBar").style.width=pct+"%";
    $("#ciCount").textContent=`${ev.done} / ${ev.total}`;
    $("#ciNow").textContent=`${AV_LABEL[ev.status]||ev.status} · ${ev.name}`;
    renderCITable();
  }else if(ev.type==="job_done"){
    const r=ev.result||{};CI.lastCounts=r.counts||{};CI.lastTestedAt=r.tested_at;
    (r.results||[]).forEach(x=>{CI.status[x.channel_id]=x.status;});
    toast(r.cancelled?"Test cancelled":`Tested ${r.tested} of ${r.total}`);
  }else if(ev.type==="job_error"){toast("Test failed: "+esc(ev.error));
  }else if(ev.type==="__end__"){closeAvailability();}
}
function closeAvailability(){
  if(CI.es){CI.es.close();CI.es=null;}CI.job=null;
  $("#ciRun").classList.remove("hidden");$("#ciCancel").classList.add("hidden");
  if(CI.sid){api(`/api/sources/${CI.sid}/intelligence`).then(d=>{renderCIStats(d);renderCIDist(d);}).catch(()=>{});}
  renderCITable();
  setTimeout(()=>$("#ciBarWrap").classList.add("hidden"),2000);
}

/* ---------- compare two playlists (metadata) ---------- */
function fillComparePlaylists(){
  const opts=STATE.sources.map(s=>`<option value="${esc(s.source_id)}">${esc(s.label)}</option>`).join("");
  const a=$("#cmpA"),b=$("#cmpB");if(!a||!b)return;
  const av=a.value,bv=b.value;
  a.innerHTML=opts;b.innerHTML=opts;
  if(STATE.sources.some(s=>s.source_id===av))a.value=av;
  if(STATE.sources.some(s=>s.source_id===bv))b.value=bv;
  else if(STATE.sources.length>1)b.selectedIndex=1;
}
const cmpPlayBtn=$("#cmpPlayBtn");
if(cmpPlayBtn)cmpPlayBtn.onclick=async()=>{
  const a=$("#cmpA").value,b=$("#cmpB").value;
  if(!a||!b||a===b)return toast("Pick two different playlists.");
  let d;try{d=await api("/api/compare/playlists",{method:"POST",
    headers:{"Content-Type":"application/json"},body:JSON.stringify({a,b})});
  }catch(e){return toast(why(e));}
  const list=(title,arr)=>`<div class="ci-block"><h3>${esc(title)} (${arr.length})</h3>`+
    (arr.length?arr.slice(0,50).map(x=>`<div class="muted sm">${esc(x)}</div>`).join(""):'<div class="muted sm">—</div>')+`</div>`;
  const changed=`<div class="ci-block"><h3>Changed metadata (${d.changed.length})</h3>`+
    (d.changed.length?d.changed.slice(0,50).map(c=>`<div class="muted sm">${esc(c.name)}: `+
      Object.keys(c.changes).join(", ")+`</div>`).join(""):'<div class="muted sm">—</div>')+`</div>`;
  const out=$("#cmpPlayOut");out.classList.remove("hidden");
  out.innerHTML=`<div class="muted sm">${esc(d.label_a)} (${esc(d.count_a)}) → ${esc(d.label_b)} (${esc(d.count_b)})`+
    ` · shared ${esc(d.shared)} · dups ${esc(d.duplicates_a)}/${esc(d.duplicates_b)}</div>`+
    `<div class="ci-dist">`+list("New",d.new)+list("Removed",d.removed)+changed+
    (d.availability_changes&&d.availability_changes.length
      ?list("Availability changed",d.availability_changes.map(c=>`${c.name}: ${c.from}→${c.to}`)):"")+`</div>`;
};

function gotoDashboard(){$$(".tab").find(t=>t.dataset.tab==="dashboard").click();}

/* ---------- compare: best source per channel ---------- */
function bestSourceCell(c){
  return c.best?`${esc(c.best.label)} <span class="muted sm">(${esc(c.best.score)})</span>`:metric(null);
}
const sourcesCell=sources=>sources.map(s=>
  `${esc(s.label)}: ${s.score==null?metric(null):esc(s.score)}`).join("<br>");
async function loadBestSources(){
  let d;
  try{d=await api("/api/compare");}catch{$("#bestTable").innerHTML="";$("#bestWins").textContent="";return;}
  const summary=d.summary||[],rows=d.channels||[];
  $("#bestWins").textContent=summary.length?
    "Serves most best: "+summary.map(w=>`${w.label} (${w.wins})`).join(" · "):"";
  const HEAD=["Channel","Category","Best source","Spread","All sources"];
  const tb=$("#bestTable");
  if(!rows.length){
    tb.innerHTML=`<tbody><tr><td class="muted">Needs a channel that is in at least two scored sources.</td></tr></tbody>`;
    return;
  }
  tb.innerHTML=`<thead><tr>${HEAD.map(h=>`<th>${esc(h)}</th>`).join("")}</tr></thead><tbody>`+
    rows.map(c=>`<tr><td>${esc(c.display)}</td><td>${fmt(c.category)}</td>`+
      `<td>${bestSourceCell(c)}</td><td>${metric(c.spread)}</td>`+
      `<td>${sourcesCell(c.sources)}</td></tr>`).join("")+`</tbody>`;
  // On a phone each row becomes a card, so every value carries its column name.
  $$("#bestTable tbody tr").forEach(tr=>[...tr.cells].forEach((td,i)=>td.dataset.label=HEAD[i]));
}

/* ---------- compare ---------- */
function renderComparePicker(){
  $("#cmpPick").innerHTML=STATE.sources.map(s=>
    `<label><input type="checkbox" value="${esc(s.source_id)}"> ${esc(s.label)}
      <span class="muted sm">(${esc(s.status)})</span></label>`).join("")
    ||`<span class="muted">Import and benchmark some sources first.</span>`;
  $$("#cmpPick input").forEach(cb=>cb.onchange=renderCompare);
}
function renderCompare(){
  const ids=$$("#cmpPick input:checked").map(c=>c.value);
  $$("#cmpPick input").forEach(c=>c.disabled=ids.length>=3&&!c.checked);
  const chosen=STATE.sources.filter(s=>ids.includes(s.source_id));
  if(chosen.length<2){$("#cmpResult").classList.add("hidden");return;}
  const rows=[
    ["Status",s=>fmt(s.status)],["Score",s=>fmt(s.score)],
    ["Channels",s=>fmt(s.channels_total)],["Tested",s=>`${fmt(s.channels_ok)}/${fmt(s.channels_tested)}`],
    ["Connect (s)",s=>metric((s.metrics||{}).avg_connect_s)],
    ["Startup (s)",s=>metric((s.metrics||{}).avg_startup_s)],
    ["TTFB (s)",s=>metric((s.metrics||{}).avg_ttfb_s)],
    ["Decode delay (s)",s=>metric((s.metrics||{}).avg_decode_delay_s)],
    ["Bitrate (kbps)",s=>metric((s.metrics||{}).avg_bitrate_kbps)],
    ["Resolution (p)",s=>metric((s.metrics||{}).avg_resolution_p)],
    ["Time stalled (%)",s=>metric((s.metrics||{}).avg_rebuffer_pct)],
    ["Worst stall (s)",s=>metric((s.metrics||{}).avg_longest_stall_s)],
    ["Recoveries",s=>metric((s.metrics||{}).avg_recoveries)],
    ["Interruptions",s=>metric((s.metrics||{}).avg_interruptions)],
    ["Decode errors",s=>metric((s.metrics||{}).avg_playback_errors)],
    ...[["Sports score","sports"],["Movies/series score","movies_series"],["Arabic score","arabic"]]
      .map(([k,g])=>[k,s=>{const x=(s.groups||{})[g];
        return !x?metric(null):x.score!=null?`${esc(x.score)} <span class="muted sm">(${esc(x.ok)}/${esc(x.tested)} of ${esc(x.total)})</span>`
          :`${metric(null)} <span class="muted sm">(${esc(x.tested)} of ${esc(x.total)} tested)</span>`;}]),
    ["Categories",s=>Object.keys(s.categories||{}).length],
    ["Languages",s=>Object.keys(s.languages||{}).length],
  ];
  let html=`<thead><tr><th>Metric</th>${chosen.map(s=>`<th>${esc(s.label)}</th>`).join("")}</tr></thead><tbody>`;
  html+=rows.map(([lbl,fn])=>`<tr><td>${esc(lbl)}</td>${chosen.map(s=>`<td>${fn(s)}</td>`).join("")}</tr>`).join("");
  html+="</tbody>";
  $("#cmpTable").innerHTML=html;$("#cmpResult").classList.remove("hidden");
}

/* ---------- paired devices ---------- */
async function loadDevices(){
  const {devices,current}=await api("/api/auth/devices");
  $("#deviceTable tbody").innerHTML=devices.map(d=>
    `<tr><td>${esc(d.name)}${d.id===current?" (this device)":""}</td>
     <td>${esc(new Date(d.last_seen*1000).toLocaleString())}</td>
     <td><button class="del" data-revoke="${esc(d.id)}">Revoke</button></td></tr>`).join("");
  $$("[data-revoke]").forEach(b=>b.onclick=async()=>{
    await api(`/api/auth/devices/${b.dataset.revoke}`,{method:"DELETE"});loadDevices();});
}
$$(".tab").find(t=>t.dataset.tab==="devices").addEventListener("click",loadDevices);

/* ---------- backup ---------- */
const PLAIN=location.protocol!=="https:"&&!["localhost","127.0.0.1","[::1]"].includes(location.hostname);
function save(blob,r){
  const a=document.createElement("a");a.href=URL.createObjectURL(blob);
  a.download=r.headers.get("Content-Disposition").split("filename=")[1];a.click();
  setTimeout(()=>URL.revokeObjectURL(a.href),60000);
}
if(PLAIN)$("#plainHttp").classList.remove("hidden");
async function busy(form,work){
  const b=$("button",form);b.disabled=true;
  try{await work();}catch(e){toast(why(e));}
  finally{b.disabled=false;}
}
$("#backupForm").onsubmit=e=>{e.preventDefault();const f=e.target,d=new FormData(f);
  if(d.get("passphrase")!==d.get("repeat"))return toast("The passphrases do not match.");
  busy(f,async()=>{
    const r=await request("/api/backup",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({passphrase:d.get("passphrase")})});
    save(await r.blob(),r);f.reset();toast("Backup downloaded");
  });};
$("#m3uForm").onsubmit=e=>{e.preventDefault();const f=e.target,d=new FormData(f);
  const favorites=!!d.get("favorites"),min_score=Number(d.get("min_score"));
  busy(f,async()=>{
    const p=await api("/api/export/playlist?"+new URLSearchParams({favorites,min_score}));
    if(!p.channels)return toast("No channel has such a score yet. A score needs at least 2 tests.");
    if(!confirm(`${p.channels} channels from: ${p.sources.join(", ")}\n\nThe file will contain the passwords `+
      "of these subscriptions in readable form. Keep it private and never share it."+
      (PLAIN?"\n\nThis connection is not encrypted, so on Wi-Fi you do not trust others could read it. "+
        "Safer: do this on the computer itself.":"")))return;
    const r=await request("/api/export/playlist",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({confirm:true,favorites,min_score})});
    save(await r.blob(),r);toast("Playlist downloaded");
  });};
$("#restoreForm").onsubmit=e=>{e.preventDefault();const f=e.target;
  if(!confirm("Replace all current sources and results with this backup?"))return;
  busy(f,async()=>{
    const r=await api("/api/restore",{method:"POST",body:new FormData(f)});
    f.reset();toast(`Restored ${r.sources} sources and ${r.results} results`);load();
  });};

$("#refreshBtn").onclick=load;
$("#filterText").oninput=renderTable;
$("#sortBy").onchange=renderTable;
load();
