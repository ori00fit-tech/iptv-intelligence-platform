const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const api = (p, o) => fetch(p, o).then(r => {
  if (r.status === 401) location.replace("/login");
  return r.ok ? r.json() : r.json().then(e => Promise.reject(e));
});
// Every value placed into innerHTML must go through esc() (or fmt(), which uses it).
const esc = v => String(v ?? "").replace(/[&<>"'`]/g, c => `&#${c.charCodeAt(0)};`);
let STATE = { sources: [], summary: {} };
let activeJob = null, es = null;

function toast(m){const t=$("#toast");t.textContent=m;t.classList.add("show");
  clearTimeout(t._t);t._t=setTimeout(()=>t.classList.remove("show"),2800);}
const plain = v => (v===null||v===undefined||v==="")?"—":v;
const fmt = v => esc(plain(v));
const metric = v => v==null ? `<span class="muted sm">UNKNOWN</span>` : esc(v);

/* ---------- tabs ---------- */
$$(".tab").forEach(t=>t.onclick=()=>{
  $$(".tab").forEach(x=>x.classList.remove("active"));
  t.classList.add("active");
  $$(".view").forEach(v=>v.classList.add("hidden"));
  $("#view-"+t.dataset.tab).classList.remove("hidden");
  if(t.dataset.tab==="compare") renderComparePicker();
});

/* ---------- dashboard ---------- */
function renderSummary(s){
  const cards=[
    ["Sources",fmt(s.sources_total),""],["Scored",fmt(s.sources_scored),"good"],
    ["Incomplete",fmt(s.sources_incomplete),""],["Channels",fmt(s.channels_total),""],
    ...(s.sources_legacy?[["Need retest",fmt(s.sources_legacy),""]]:[]),
    ["Best overall",fmt(s.best_overall),"accent"],
    ["Fastest startup",fmt(s.fastest_startup),"accent"],
    ["Highest bitrate",fmt(s.highest_bitrate),"accent"],
    ["Most stable",fmt(s.most_stable),"accent"],
    ["Best sports",fmt(s.best_sports),""],
    ["Best Arabic",fmt(s.best_arabic),""],
    ["Best movies/series",fmt(s.best_movies_series),""],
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
        · <button class="linkbtn" data-hist="${esc(r.source_id)}">Log</button>
        · <button class="del" data-del="${esc(r.source_id)}" title="Archive" aria-label="Archive">✕</button></td></tr>`;
  }).join("")||`<tr><td colspan="12" class="muted">No sources yet — use the Import tab.</td></tr>`;
  $$("[data-run]",tb).forEach(b=>b.onclick=()=>startJob(b.dataset.run));
  $$("[data-del]",tb).forEach(b=>b.onclick=()=>delSource(b.dataset.del));
  $$("[data-hist]",tb).forEach(b=>b.onclick=()=>showHistory(b.dataset.hist));
}
async function load(){
  const d=await api("/api/dashboard");STATE=d;renderSummary(d.summary);renderTable();loadArchive();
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
    `<tr><td>${esc(new Date(r.created_at*1000).toLocaleString())}</td>
     <td>${r.trust==="TRUSTED"?`<span class="pill ${esc(r.status)}">${esc(r.status)}</span>`
        :`<span class="pill LEGACY_UNTRUSTED">LEGACY_UNTRUSTED</span>`}</td>
     <td>${r.trust==="TRUSTED"?fmt(r.score):`<s class="muted">${fmt(r.score)}</s>`}</td></tr>`).join("")
    ||`<tr><td colspan="3" class="muted">No runs yet.</td></tr>`;
  $("#historyPanel").classList.remove("hidden");
  $("#historyPanel").scrollIntoView({behavior:"smooth"});
}
$("#histClose").onclick=()=>$("#historyPanel").classList.add("hidden");

/* ---------- live benchmark job (SSE) ---------- */
function startJob(sid){
  if(activeJob){toast("A benchmark is already running.");return;}
  const sample=parseInt($("#sampleSize").value)||null;
  const src=STATE.sources.find(s=>s.source_id===sid);
  api(`/api/sources/${sid}/benchmark`,{method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({sample_size:sample})})
    .then(job=>openLive(job.job_id, src?src.label:sid))
    .catch(e=>toast("Could not start: "+(e.detail||"error")));
}
function openLive(jid,label){
  activeJob=jid;
  const p=$("#livePanel");p.classList.remove("hidden");
  $("#liveLabel").textContent="Benchmark · "+label;
  $("#liveLog").innerHTML="";$("#liveBar").style.width="0%";
  setLiveStatus("running");$("#liveCount").textContent="0 / 0";$("#liveNow").textContent="";
  es=new EventSource(`/api/jobs/${jid}/events`);
  es.onmessage=ev=>handleEvent(JSON.parse(ev.data));
  es.onerror=()=>{/* stream closed */};
}
function setLiveStatus(s){const el=$("#liveStatus");el.textContent=s;el.className="pill "+s;}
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
  if(es){es.close();es=null;}activeJob=null;load();
  setTimeout(()=>$("#livePanel").classList.add("hidden"),2500);
}
const ctrl=(a)=>{if(!activeJob)return;
  api(`/api/jobs/${activeJob}/${a}`,{method:"POST"}).catch(e=>toast(e.detail||"error"));};
$("#pauseBtn").onclick=()=>ctrl("pause");
$("#resumeBtn").onclick=()=>ctrl("resume");
$("#cancelBtn").onclick=()=>ctrl("cancel");

/* ---------- import forms ---------- */
$("#importForm").onsubmit=async e=>{e.preventDefault();
  const fd=new FormData(e.target);
  if(!fd.get("playlist_text")&&!(fd.get("file")&&fd.get("file").name))
    return toast("Paste a playlist or choose a file.");
  try{const r=await api("/api/sources/import",{method:"POST",body:fd});
    toast(`Imported ${r.channels_total} channels (${r.duplicates_removed} dupes removed)`);
    e.target.reset();load();gotoDashboard();
  }catch(err){toast("Import failed: "+(err.detail||"error"));}
};
$("#urlForm").onsubmit=async e=>{e.preventDefault();
  const fd=new FormData(e.target);
  try{const r=await api("/api/sources/import_url",{method:"POST",body:fd});
    toast(`Imported ${r.channels_total} channels from URL`);
    e.target.reset();load();gotoDashboard();
  }catch(err){toast("URL import blocked/failed: "+(err.detail||"error"));}
};
$("#invForm").onsubmit=async e=>{e.preventDefault();
  const fd=new FormData(e.target);
  try{const res=await api("/api/inventory",{method:"POST",body:fd});
    const out=$("#invOut");out.classList.remove("hidden");
    out.textContent=`Records: ${res.total_records}  ·  Distinct portals: ${res.distinct_portals}`+
      ` (single: ${res.single_portal})\nActive: ${res.active}  ·  Expired: ${res.expired}`+
      `  ·  Unknown: ${res.expiry_unknown}\n\n`+
      res.records.map(r=>`#${String(r.index).padStart(2)}  ${r.mac_masked}  `+
        `${r.expired===null?"?":r.expired?"EXPIRED":"active"}  ${r.expiry_raw||""}`).join("\n")+
      `\n\n${res.note}`;
  }catch(err){toast("Inventory failed: "+(err.detail||"error"));}
};
function gotoDashboard(){$$(".tab").find(t=>t.dataset.tab==="dashboard").click();}

/* ---------- compare ---------- */
function renderComparePicker(){
  $("#cmpPick").innerHTML=STATE.sources.map(s=>
    `<label><input type="checkbox" value="${esc(s.source_id)}"> ${esc(s.label)}
      <span class="muted sm">(${esc(s.status)})</span></label>`).join("")
    ||`<span class="muted">Import and benchmark some sources first.</span>`;
  $$("#cmpPick input").forEach(cb=>cb.onchange=renderCompare);
}
function renderCompare(){
  const ids=$$("#cmpPick input:checked").map(c=>c.value).slice(0,3);
  const chosen=STATE.sources.filter(s=>ids.includes(s.source_id));
  if(chosen.length<2){$("#cmpResult").classList.add("hidden");return;}
  const rows=[
    ["Status",s=>fmt(s.status)],["Score",s=>fmt(s.score)],
    ["Channels",s=>fmt(s.channels_total)],["Tested",s=>`${fmt(s.channels_ok)}/${fmt(s.channels_tested)}`],
    ["Connect (s)",s=>metric((s.metrics||{}).avg_connect_s)],
    ["Startup (s)",s=>metric((s.metrics||{}).avg_startup_s)],
    ["Bitrate (kbps)",s=>metric((s.metrics||{}).avg_bitrate_kbps)],
    ["Resolution (p)",s=>metric((s.metrics||{}).avg_resolution_p)],
    ["Time stalled (%)",s=>metric((s.metrics||{}).avg_rebuffer_pct)],
    ["Interruptions",s=>metric((s.metrics||{}).avg_interruptions)],
    ["Decode errors",s=>metric((s.metrics||{}).avg_playback_errors)],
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
if(location.protocol!=="https:"&&!["localhost","127.0.0.1","[::1]"].includes(location.hostname))
  $("#plainHttp").classList.remove("hidden");
async function busy(form,work){
  const b=$("button",form);b.disabled=true;
  try{await work();}catch(e){toast(e.detail||"Failed. Is the app still running?");}
  finally{b.disabled=false;}
}
$("#backupForm").onsubmit=e=>{e.preventDefault();const f=e.target,d=new FormData(f);
  if(d.get("passphrase")!==d.get("repeat"))return toast("The passphrases do not match.");
  busy(f,async()=>{
    const r=await fetch("/api/backup",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({passphrase:d.get("passphrase")})});
    if(!r.ok)throw await r.json();
    const a=document.createElement("a");a.href=URL.createObjectURL(await r.blob());
    a.download=r.headers.get("Content-Disposition").split("filename=")[1];a.click();
    setTimeout(()=>URL.revokeObjectURL(a.href),60000);f.reset();toast("Backup downloaded");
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
