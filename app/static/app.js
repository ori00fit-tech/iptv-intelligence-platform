const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const api = (p, o) => fetch(p, o).then(r => r.ok ? r.json() : r.json().then(e => Promise.reject(e)));
let STATE = { sources: [], summary: {} };
let activeJob = null, es = null;

function toast(m){const t=$("#toast");t.textContent=m;t.classList.add("show");
  clearTimeout(t._t);t._t=setTimeout(()=>t.classList.remove("show"),2800);}
const fmt = v => (v===null||v===undefined||v==="")?"—":v;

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
    ["Sources",s.sources_total,""],["Scored",s.sources_scored,"good"],
    ["Incomplete",s.sources_incomplete,""],["Channels",s.channels_total,""],
    ["Best overall",fmt(s.best_overall),"accent"],
    ["Fastest startup",fmt(s.fastest_startup),"accent"],
    ["Highest bitrate",fmt(s.highest_bitrate),"accent"],
    ["Most stable",fmt(s.most_stable),"accent"],
    ["Best sports",fmt(s.best_sports),""],
    ["Best Arabic",fmt(s.best_arabic),""],
    ["Best movies/series",fmt(s.best_movies_series),""],
  ];
  $("#summaryCards").innerHTML=cards.map(([k,v,c])=>
    `<div class="card"><div class="k">${k}</div><div class="v ${c}">${v}</div></div>`).join("");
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
    const score=r.score==null?"<span class='pill INCOMPLETE'>—</span>":`<span class="score">${r.score}</span>`;
    return `<tr>
      <td>${i+1}</td><td>${r.label||""}</td>
      <td><span class="pill ${r.status}">${r.status}</span></td>
      <td>${score}</td><td>${fmt(r.channels_ok)}/${fmt(r.channels_tested)}</td>
      <td>${fmt(m.avg_startup_s)}</td><td>${fmt(m.avg_bitrate_kbps)}</td>
      <td>${fmt(m.avg_resolution_p)}</td><td>${fmt(m.avg_playback_errors)}</td>
      <td><button class="linkbtn" data-run="${r.source_id}">Test</button>
        · <button class="linkbtn" data-hist="${r.source_id}">Log</button>
        · <button class="del" data-del="${r.source_id}">✕</button></td></tr>`;
  }).join("")||`<tr><td colspan="10" class="muted">No sources yet — use the Import tab.</td></tr>`;
  $$("[data-run]",tb).forEach(b=>b.onclick=()=>startJob(b.dataset.run));
  $$("[data-del]",tb).forEach(b=>b.onclick=()=>delSource(b.dataset.del));
  $$("[data-hist]",tb).forEach(b=>b.onclick=()=>showHistory(b.dataset.hist));
}
async function load(){
  const d=await api("/api/dashboard");STATE=d;renderSummary(d.summary);renderTable();
}
async function delSource(sid){await api(`/api/sources/${sid}`,{method:"DELETE"});toast("Deleted");load();}
async function showHistory(sid){
  const src=STATE.sources.find(s=>s.source_id===sid);
  const {runs}=await api(`/api/sources/${sid}/history`);
  $("#historyTitle").textContent="History — "+(src?src.label:sid);
  $("#histTable tbody").innerHTML=runs.map(r=>
    `<tr><td>${new Date(r.created_at*1000).toLocaleString()}</td>
     <td><span class="pill ${r.status}">${r.status}</span></td>
     <td>${r.score==null?"—":r.score}</td></tr>`).join("")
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
      `${fmt(r.height&&r.height+"p")} · ${fmt(r.avg_bitrate_kbps&&r.avg_bitrate_kbps+"k")} · `+
      `${fmt(r.time_to_first_frame_s&&r.time_to_first_frame_s+"s")}`;
    log.prepend(line);
  }
  else if(ev.type==="job_paused"){setLiveStatus("paused");}
  else if(ev.type==="job_resumed"){setLiveStatus("running");}
  else if(ev.type==="job_done"||ev.type==="job_cancelled"){
    setLiveStatus(ev.type==="job_done"?"completed":"cancelled");
    $("#liveNow").textContent=ev.score!=null?("score "+ev.score):"";
    toast(ev.type==="job_done"?`Done · score ${fmt(ev.score)}`:"Cancelled");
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
    `<label><input type="checkbox" value="${s.source_id}"> ${s.label}
      <span class="muted sm">(${s.status})</span></label>`).join("")
    ||`<span class="muted">Import and benchmark some sources first.</span>`;
  $$("#cmpPick input").forEach(cb=>cb.onchange=renderCompare);
}
function renderCompare(){
  const ids=$$("#cmpPick input:checked").map(c=>c.value).slice(0,3);
  const chosen=STATE.sources.filter(s=>ids.includes(s.source_id));
  if(chosen.length<2){$("#cmpResult").classList.add("hidden");return;}
  const rows=[
    ["Status",s=>s.status],["Score",s=>fmt(s.score)],
    ["Channels",s=>s.channels_total],["Tested",s=>`${fmt(s.channels_ok)}/${fmt(s.channels_tested)}`],
    ["Startup (s)",s=>fmt((s.metrics||{}).avg_startup_s)],
    ["Bitrate (kbps)",s=>fmt((s.metrics||{}).avg_bitrate_kbps)],
    ["Resolution (p)",s=>fmt((s.metrics||{}).avg_resolution_p)],
    ["Errors",s=>fmt((s.metrics||{}).avg_playback_errors)],
    ["Categories",s=>Object.keys(s.categories||{}).length],
    ["Languages",s=>Object.keys(s.languages||{}).length],
  ];
  let html=`<thead><tr><th>Metric</th>${chosen.map(s=>`<th>${s.label}</th>`).join("")}</tr></thead><tbody>`;
  html+=rows.map(([lbl,fn])=>`<tr><td>${lbl}</td>${chosen.map(s=>`<td>${fn(s)}</td>`).join("")}</tr>`).join("");
  html+="</tbody>";
  $("#cmpTable").innerHTML=html;$("#cmpResult").classList.remove("hidden");
}

$("#refreshBtn").onclick=load;
$("#filterText").oninput=renderTable;
$("#sortBy").onchange=renderTable;
load();
