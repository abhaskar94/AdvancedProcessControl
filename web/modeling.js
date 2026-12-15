import { LOGO } from "/web/logo.js";
import { cssVar, wireTheme } from "/web/theme.js";
const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const el = (tag, props = {}, children = []) => {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) k === "class" ? n.className = v : k === "text" ? n.textContent = v : n.setAttribute(k, v);
  children.forEach(c => n.append(c)); return n;
};
const names = { pump_sp: "Feed pump P-101", flow: "Feed flow FT-101", bath_sp: "Bath TC-101 setpoint", bath: "Bath temperature TT-101",
  CA0: "Feed A concentration", act: "Reagent activity", Tin: "Feed temperature", A_meas: "Residual A", B_meas: "Product B",
  C_meas: "Impurity C (over-reaction)", D_meas: "Impurity D (dimer)", T_out_meas: "Outlet temperature TT-102",
  A_true: "Residual A (true)", B_true: "Product B (true)", C_true: "Impurity C (true)", D_true: "Impurity D (true)" };
const units = { pump_sp:"mL/min", flow:"mL/min", bath_sp:"°C", bath:"°C", CA0:"mol/L", act:"×", Tin:"°C", A_meas:"mol/L", B_meas:"mol/L", C_meas:"mol/L", D_meas:"mol/L", T_out_meas:"°C" };
const COLORS = ["#59a8ff", "#e49864", "#72d4a3", "#b993ff", "#f2d453"];
// model prediction: orange dashed, clearly apart from the blue measurement (colours follow the light/dark view)
let state = { libraries:[], dataset:null, result:null, job:{state:"empty"}, logs:[] }, series = null, chosenIn=[], chosenOut=[], selectedLib="gekko", selectedStructure="fopdt", viewWindow=0, viewEnd=null, timer=null, paramsCache={};
let toastTimer;

async function api(url, options) {
  const r = await fetch(url, options), body = await r.json();
  if (!r.ok || body.error) throw new Error(body.error || `Request failed (${r.status})`);
  return body;
}
function toast(msg) { const t=$("#mw-toast"); t.textContent=msg; t.classList.add("on"); clearTimeout(toastTimer); toastTimer=setTimeout(()=>t.classList.remove("on"),3000); }
function setJob(job) { state.job=job; const n=$("#fit-state"); n.textContent=job.message || job.state; n.className=`mw-state ${job.state}`;
  const busy=job.state==="fitting"||job.state==="searching"; $("#train-model").disabled=!state.dataset||busy; $("#reset-fit").disabled=!state.result||busy;
  const sb=$("#search-settings"); sb.disabled=!state.dataset||job.state==="fitting"; sb.classList.toggle("stop",job.state==="searching");
  sb.innerHTML=job.state==="searching"?`Stop Search <small>${escapeHtml(job.message||"")}</small>`:"Search Settings <small>Try combinations, rank by AIC or BIC</small>";
  $("#search-results-link").hidden=!state.search; }
function libObj() { return state.libraries.find(l=>l.id===selectedLib); }
function structureObj() { return libObj()?.structures.find(s=>s.id===selectedStructure); }
function selectedNames() { return [...new Set([...chosenIn,...chosenOut])]; }

function makeWindows() {
  const host=$("#windows"), list=[[600,"10 min"],[1800,"30 min"],[3600,"1 h"],[14400,"4 h"],[43200,"12 h"],[0,"All"]];
  host.replaceChildren(...list.map(([v,label])=>{ const b=el("button",{text:label}); if(v===viewWindow)b.classList.add("on"); b.onclick=()=>{viewWindow=v; viewEnd=null; makeWindows(); loadData();}; return b; }));
  $("#period-prev").onclick=()=>moveView(-1); $("#period-later").onclick=()=>moveView(1);
}
function moveView(dir) { if(!state.dataset)return; let span=viewWindow || (state.dataset.t1-state.dataset.t0); span=Math.max(span,1); const end=viewEnd??state.dataset.t1; viewEnd=Math.max(state.dataset.t0,Math.min(state.dataset.t1,end+dir*span*.75)); loadData(); }

function renderLibraries() {
  const host=$("#library-list"); host.replaceChildren();
  if(!state.libraries.some(l=>l.id===selectedLib&&l.available)) selectedLib=state.libraries.find(l=>l.available)?.id || selectedLib;
  state.libraries.forEach(lib=>{
    const radio=el("input",{type:"radio",name:"library",value:lib.id}); radio.checked=lib.id===selectedLib; radio.disabled=!lib.available;
    const row=el("label",{class:"mw-lib",title:lib.available?lib.about:(lib.why||"Library is not installed")});
    row.append(radio,el("span",{text:lib.name}),el("small",{text:lib.available?`v${lib.version}`:"Unavailable"}));
    radio.onchange=()=>{selectedLib=lib.id; selectedStructure=lib.structures[0]?.id; renderStructures(); updateHeader();}; host.append(row);
  });
  renderStructures(); updateHeader();
}
function renderStructures() {
  const lib=libObj(), select=$("#structure-select"); select.replaceChildren();
  (lib?.structures||[]).forEach(s=>{const o=el("option",{value:s.id,text:`${s.name} (${s.family})`}); o.disabled=!!s.planned; select.append(o);});
  if(!lib?.structures?.some(s=>s.id===selectedStructure&&!s.planned)) selectedStructure=lib?.structures.find(s=>!s.planned)?.id;
  select.value=selectedStructure||""; select.disabled=!select.options.length;
  select.onchange=()=>{selectedStructure=select.value; renderParams(); renderStructureAbout(); updateHeader();};
  renderParams(); renderStructureAbout();
}
function renderStructureAbout() {
  const s=structureObj(); $("#structure-about").textContent=s?.about||"Choose an available model structure.";
}
function renderParams() {
  const host=$("#params-list"), st=structureObj(); host.replaceChildren();
  (st?.params||[]).forEach(p=>{
    const id=`p-${p.key}`, wrap=el("div",{class:"mw-param-row"}), label=el("label",{for:id,text:p.label}); let input;
    const saved=paramsCache[`${selectedLib}/${selectedStructure}/${p.key}`]; const value=saved??p.default;
    if(p.kind==="choice") { input=el("select",{id}); (p.choices||[]).forEach(c=>input.append(el("option",{value:c[0],text:c[1]}))); input.value=value; }
    else if(p.kind==="bool") { input=el("input",{id,type:"checkbox"}); input.checked=!!value; }
    else input=el("input",{id,type:p.kind==="int"?"number":p.kind==="float"?"number":"text",value});
    if(p.min!==undefined)input.min=p.min;if(p.max!==undefined)input.max=p.max;if(p.step!==undefined)input.step=p.step; if(p.help)input.title=p.help;
    input.onchange=()=>paramsCache[`${selectedLib}/${selectedStructure}/${p.key}`]=p.kind==="bool"?input.checked:input.value;
    wrap.append(label,input);host.append(wrap);
  });
}
function renderVariableLists() {
  for(const [type,hostId,sel] of [["in","#input-list",chosenIn],["out","#output-list",chosenOut]]){
    const host=$(hostId);host.replaceChildren(); const cols=usableColumns();
    cols.forEach((c,i)=>{
      const row=el("label",{title:c.constant?`${c.name}: does not change in this file, so it cannot be modelled`:c.name}), cb=el("input",{type:"checkbox",value:c.name});cb.checked=sel.includes(c.name);cb.disabled=c.constant;
      cb.onchange=()=>{let arr=type==="in"?chosenIn:chosenOut; if(cb.checked){ if(arr.length>=5){cb.checked=false;toast("Choose up to five variables in each column.");return;} arr.push(c.name);}else arr=arr.filter(n=>n!==c.name); if(type==="in")chosenIn=arr;else chosenOut=arr; renderCharts();loadData();$("#train-model").disabled=!state.dataset||state.job.state==="fitting"||state.job.state==="searching";};
      row.append(cb,el("span",{text:`${names[c.name]||c.name} · ${c.name}`}));host.append(row);
    });
  }
}
function usableColumns() { return (state.dataset?.columns||[]).filter(c=>!c.counter); }
function inferVariables() {
  // first guesses only: the setpoints as inputs, product B and outlet temperature as outputs
  const cols=usableColumns().filter(c=>!c.constant).map(c=>c.name);
  const pick=regex=>cols.find(n=>regex.test(n)&&!/^true_|_true$/i.test(n));
  chosenIn=[pick(/pump_sp|flow_sp|pump.*set/i),pick(/bath_sp|bath.*set/i)].filter(Boolean);
  if(!chosenIn.length)chosenIn=cols.slice(0,Math.min(2,cols.length));
  chosenOut=[pick(/B_meas|AT101_B|product.*B/i),pick(/T_out_meas|TT102|outlet/i)].filter(n=>n&&!chosenIn.includes(n));
  if(!chosenOut.length)chosenOut=cols.filter(n=>!chosenIn.includes(n)).slice(0,1);
}
function defaultSampleTime(d) {
  // about 1,000 samples over the file: enough detail, and small enough for the estimators to solve quickly
  const raw=Math.max(d.dt||1,(d.t1-d.t0)/1000), steps=[1,2,5,10,15,20,30,60,120,300,600];
  return steps.find(v=>v>=raw)||Math.ceil(raw);
}
function updateHeader() {
  const lib=libObj(); $("#active-library").textContent=lib?.name||"—";
  const d=state.dataset; $("#data-name").innerHTML=`<i class="dot ${d?"ok":""}"></i> ${d?escapeHtml(d.name):"No dataset"}`;
  if(d){$("#time-range").textContent=`${formatTime(d.t0)} – ${formatTime(d.t1)}`;$("#dataset-summary").textContent=`Dataset: ${d.rows.toLocaleString()} timesteps  |  Train/Validation split: ${$("#split").value}/${100-$("#split").value}`;}
  else {$("#time-range").textContent="—";$("#dataset-summary").textContent="Upload a CSV file to start";}
}
function escapeHtml(s){return String(s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"}[c]));}
function formatTime(t) { if(!Number.isFinite(+t))return "—"; const d=state.dataset; if(d?.time_kind==="datetime")return new Date(t*1000).toLocaleString([], {month:"short",day:"2-digit",hour:"2-digit",minute:"2-digit"}); return `${(+t).toFixed(+(t%1?1:0))} s`; }

async function loadData() {
  if(!state.dataset)return;
  const end=viewEnd??state.dataset.t1, span=viewWindow||Math.max(1,state.dataset.t1-state.dataset.t0), start=Math.max(state.dataset.t0,end-span);
  try { series=await api(`/api/modeling/data?names=${encodeURIComponent(selectedNames().join(","))}&t0=${start}&t1=${end}`); renderCharts(); }
  catch(e){toast(e.message);}
}
function renderCharts() {
  renderChartColumn("input-charts",chosenIn,"input"); renderChartColumn("output-charts",chosenOut,"output");
}
function renderChartColumn(id, vars, type) {
  const host=$("#"+id); host.replaceChildren();
  if(!vars.length){host.append(el("div",{class:"mw-chart-empty",text:!state.dataset?"Upload a CSV file to start (Upload New CSV, top right).":type==="input"?"Choose input variables from the model setup panel.":"Choose output variables to predict."}));return;}
  vars.forEach((key,index)=>{
    const card=el("article",{class:"mw-chart"}), head=el("div",{class:"mw-chart-head"});
    head.append(el("span",{class:"mw-chart-title",text:names[key]||key}),el("span",{class:"mw-chart-unit",text:units[key]||""}),el("span",{class:"mw-chart-tag",text:key}));
    const legend=el("span",{class:"mw-chart-legend"}); const showPred=type==="output"&&state.result&&$("#show-predictions").checked;
    legend.innerHTML=`<span><i class="mw-swatch"></i>${type==="input"?"Experimental data":"Experimental"}</span>${showPred?`<span><i class="mw-swatch pred"></i>Model Prediction (${escapeHtml(state.result.library)})</span>`:""}`;
    head.append(legend); const latest=series?.[key]?.at(-1); if(latest!==undefined)head.append(el("span",{class:"mw-chart-value",text:`${key==="act"?Number(latest).toFixed(3):Number(latest).toFixed(3)} ${units[key]||""}`}));
    const canvas=el("canvas",{"aria-label":`${names[key]||key} ${type} trend`});card.append(head,canvas);host.append(card);
    requestAnimationFrame(()=>drawChart(canvas,key,type,index));
  });
}
function drawChart(canvas,key,type,index) {
  const dpr=window.devicePixelRatio||1, rect=canvas.getBoundingClientRect(); if(!rect.width||!rect.height)return;
  canvas.width=Math.round(rect.width*dpr);canvas.height=Math.round(rect.height*dpr);const c=canvas.getContext("2d");c.scale(dpr,dpr);
  const W=rect.width,H=rect.height,L=44,R=8,T=4,B=18, pw=W-L-R, ph=H-T-B;
  const t=series?.t||[], y=series?.[key]||[], pred=state.result?.pred?.[key], pt=state.result?.t;
  const merged=[]; for(let i=0;i<y.length;i++)if(Number.isFinite(y[i]))merged.push(y[i]);
  if(type==="output"&&pred)for(const v of pred)if(Number.isFinite(v))merged.push(v);
  if(!merged.length)return;let ymin=Math.min(...merged),ymax=Math.max(...merged);if(ymax-ymin<1e-9){ymax+=1;ymin-=1;}const pad=(ymax-ymin)*.12;ymin-=pad;ymax+=pad;
  const xmin=t[0],xmax=t.at(-1)||xmin+1,xspan=Math.max(1e-9,xmax-xmin);
  const GRID=cssVar("--grid"),GRID2=cssVar("--grid-2"),AXIS=cssVar("--axis"),MEAS=cssVar("--meas"),PRED=cssVar("--pred");
  c.font="11px Segoe UI";c.textBaseline="middle";c.lineWidth=1;
  for(let i=0;i<3;i++){const yy=T+ph*i/2,val=ymax-(ymax-ymin)*i/2;c.strokeStyle=GRID;c.beginPath();c.moveTo(L,yy);c.lineTo(W-R,yy);c.stroke();c.fillStyle=AXIS;c.textAlign="right";c.fillText(formatNumber(val),L-5,yy);}
  for(let i=0;i<4;i++){const xx=L+pw*i/3,ti=xmin+xspan*i/3;c.strokeStyle=GRID2;c.beginPath();c.moveTo(xx,T);c.lineTo(xx,T+ph);c.stroke();c.fillStyle=AXIS;c.textAlign=i===0?"left":i===3?"right":"center";c.fillText(axisTime(ti),xx,T+ph+B/2);}
  if(type==="output"&&state.result?.t_split){const x=L+(state.result.t_split-xmin)/xspan*pw;c.strokeStyle=cssVar("--accent-text");c.setLineDash([4,4]);c.beginPath();c.moveTo(x,T);c.lineTo(x,T+ph);c.stroke();c.setLineDash([]);}
  drawLine(c,t,y,MEAS,L,T,pw,ph,xmin,xmax,ymin,ymax);
  if(type==="output"&&pred&&$("#show-predictions").checked)drawLine(c,pt,pred,PRED,L,T,pw,ph,xmin,xmax,ymin,ymax,[6,3]);
  const metrics=state.result?.metrics?.val, oi=state.result?.outputs?.indexOf(key), m=oi>=0?metrics?.[oi]:null;
  if(m&&m.rmse!==null){c.fillStyle=cssVar("--panel-2");c.fillRect(W-128,T+2,121,16);c.fillStyle=cssVar("--text");c.textAlign="right";c.fillText(`RMSE ${formatNumber(m.rmse)} | R² ${m.r2===null?"—":formatNumber(m.r2)}`,W-10,T+10);}
}
function drawLine(c,tx,yy,color,L,T,pw,ph,xmin,xmax,ymin,ymax,dash=[]){if(!tx||!yy)return;c.setLineDash(dash);c.beginPath();let on=false;for(let i=0;i<Math.min(tx.length,yy.length);i++){if(!Number.isFinite(yy[i])){on=false;continue;}const x=L+(tx[i]-xmin)/(xmax-xmin||1)*pw,y=T+(ymax-yy[i])/(ymax-ymin)*ph;if(!on){c.moveTo(x,y);on=true;}else c.lineTo(x,y);}c.strokeStyle=color;c.lineWidth=dash.length?1.8:1.35;c.stroke();c.setLineDash([]);}
function formatNumber(v){if(v===null||v===undefined||v===""||!Number.isFinite(+v))return "—";const n=+v;return Math.abs(n)>=100? n.toFixed(0):Math.abs(n)>=10?n.toFixed(1):n.toFixed(2);}
function axisTime(t){if(state.dataset?.time_kind==="datetime")return new Date(t*1000).toLocaleTimeString([],{hour:"2-digit",minute:"2-digit"});const elapsed=t-(state.dataset?.t0||0);return `${Math.round(elapsed)}s`;}

async function onUpload(file) {
  if(!file)return;if(file.size>16*1024*1024){toast("CSV is larger than the 16 MB upload limit.");return;}
  setJob({state:"loading",message:"Reading CSV…"});
  try { const csv=await file.text(), body=await api("/api/modeling/upload",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({name:file.name,csv})});
    state.dataset=body.dataset;state.result=null;viewEnd=null;viewWindow=0;$("#sample-time").value=defaultSampleTime(body.dataset);inferVariables();renderVariableLists();makeWindows();renderCharts();updateHeader();setJob({state:"ready",message:"Data loaded. Configure the model and train."});await loadData();toast(`Loaded ${body.dataset.rows.toLocaleString()} time steps.`);
  } catch(e){setJob({state:state.dataset?"ready":"error",message:e.message});toast(e.message);}
}
function paramValues() { const out={};(structureObj()?.params||[]).forEach(p=>{const x=$("#p-"+p.key);if(x)out[p.key]=p.kind==="bool"?x.checked:x.value;});return out; }
function trainRequest(){const d=state.dataset,t0=d.t0,t1=d.t1,ratio=Number($("#split").value)/100;return {library:selectedLib,structure:selectedStructure,inputs:chosenIn,outputs:chosenOut,t_start:t0,t_end:t1,t_split:t0+(t1-t0)*ratio,Ts:Number($("#sample-time").value),prediction_horizon:Number($("#prediction-horizon").value),control_horizon:Number($("#control-horizon").value),params:paramValues(),step_horizon:Math.min(3600,Math.max(600,t1-t0))};}
async function train() { if(!state.dataset)return;const body=trainRequest();if(!body.inputs.length||!body.outputs.length){toast("Choose at least one input and one output.");return;}if(!Number.isFinite(body.Ts)||body.Ts<=0){toast("Sample time must be greater than zero.");return;}
  try {await api("/api/modeling/train",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});state.result=null;renderCharts();setJob({state:"fitting",message:"Starting model fit…"});poll();}
  catch(e){toast(e.message);}
}
async function poll(){clearTimeout(timer);try{const s=await api("/api/modeling/state");state.job=s.job;state.result=s.result;state.logs=s.logs||[];state.search=s.search;setJob(s.job);
  if(s.job.state==="searching"){if($("#mw-dialog").open&&$("#dialog-title").textContent.startsWith("Search results"))openSearchResults();timer=setTimeout(poll,1200);return;}
  if(searchWatching){searchWatching=false;const r=s.search?.rows.find(x=>x.i===s.search.shown);if(r)applySearchSetup(s.search,r);renderCharts();state.job={...s.job,state:"shown"};if(s.search)openSearchResults();return;}if(state.result&&s.job.state==="complete"&&state.job.state!=="shown"){renderCharts();toast("Fit complete. Validation fit is on each output chart; Review Model Metrics has the details.");state.job={...s.job,state:"shown"};}else if(state.result)renderCharts();if(s.job.state==="fitting")timer=setTimeout(poll,1200);}
  catch(e){setJob({state:"error",message:e.message});}}

function showTheory(){const s=structureObj();$("#dialog-title").textContent=s?`${s.name} — theory & equations`:"Model Theory & Governing Equations";
  const body=$("#dialog-body");body.innerHTML=`<p><b>What this screen does.</b> It identifies a dynamic relationship between selected experimental inputs and measured outputs. A model is fitted on the training segment, then run freely on the later validation segment.</p>
    ${s?`<p>${escapeHtml(s.about)}</p><h3>Model structure</h3><p><code>${escapeHtml(s.name)}</code> · ${s.linear?"Linear model":"Nonlinear model"} · ${escapeHtml(s.family)}</p>`:""}
    <h3>How to read the comparison</h3><ul><li>Blue is the experimental signal. The orange dashed line is the model's free-run prediction.</li><li>The vertical marker shows the training/validation boundary.</li><li>Validation root mean squared error (RMSE) and coefficient of determination (R²) summarize prediction error over the validation period.</li><li>Fits can look good inside the training range and still fail after a large operating change. Check excitation, operating range, physical plausibility and stability before using a model in control.</li></ul>
    <p>Model Theory pages describe the selected equations and parameters. Candidate fits are analysis results only; this page does not connect a fitted model to plant setpoints.</p>`;$("#mw-dialog").showModal();}
function paramTable(r){
  const label=p=>!p?"Whole model":p[1]===null||p[1]===undefined?`${r.outputs[p[0]]}`:`${r.outputs[p[0]]} ← ${r.inputs[p[1]]}`;
  const groups=new Map();
  for(const row of r.table||[]){const k=label(row.pair);if(!groups.has(k))groups.set(k,[]);groups.get(k).push(row);}
  let html='<div class="mw-table-wrap"><table class="mw-params-table"><thead><tr><th>Parameter</th><th>Value</th><th>Note</th></tr></thead><tbody>';
  for(const [k,rows] of groups){html+=`<tr class="grp"><th colspan="3">${escapeHtml(k)}</th></tr>`;
    for(const row of rows)html+=`<tr><td>${escapeHtml(row.name)}</td><td class="num">${row.value===null||row.value===undefined?escapeHtml(row.text||"—"):escapeHtml(sig(row.value))}</td><td>${escapeHtml(row.note||"")}</td></tr>`;}
  return html+"</tbody></table></div>";
}
function sig(v){const a=Math.abs(v);return a!==0&&(a<1e-3||a>=1e5)?v.toExponential(3):(+v.toPrecision(4)).toString();}
function openMetrics(scroll=true){if(!state.result){toast("Train a model to review validation metrics.");return;}const r=state.result,body=$("#dialog-body");$("#dialog-title").textContent="Model validation metrics";
  const rows=r.outputs.map((n,i)=>{const a=r.metrics.train[i],b=r.metrics.val[i];return `<tr><th>${escapeHtml(names[n]||n)}</th><td>${formatNumber(a?.fit)}%</td><td>${formatNumber(b?.fit)}%</td><td>${formatNumber(b?.rmse)} ${escapeHtml(units[n]||"")}</td><td>${formatNumber(b?.r2)}</td></tr>`;}).join("");
  body.innerHTML=`<p><b>${escapeHtml(r.library)} · ${escapeHtml(r.structure)}</b> · ${r.seconds}s · Sample time ${r.Ts}s</p><div class="mw-table-wrap"><table><thead><tr><th>Output</th><th>Training fit</th><th>Validation fit</th><th>Validation RMSE</th><th>Validation R²</th></tr></thead><tbody>${rows}</tbody></table></div>${r.notes?.length?`<h3>Fit notes</h3><ul>${r.notes.map(x=>`<li>${escapeHtml(x)}</li>`).join("")}</ul>`:""}<h3>Parameters and gains</h3>${paramTable(r)}`;
  $("#mw-dialog").showModal();if(scroll)$("#outputs-title").scrollIntoView({behavior:"smooth",block:"start"});}

async function init(){
  $("#mw-logo").innerHTML=LOGO; wireTheme();
  makeWindows(); $("#split").oninput=()=>{$("#split-value").textContent=`${$("#split").value} / ${100-$("#split").value}`;updateHeader();};
  $("#csv-file").onchange=e=>onUpload(e.target.files[0]);$("#train-model").onclick=train;$("#show-predictions").onchange=renderCharts;window.addEventListener("resize",renderCharts);
  $("#review-metrics").onclick=()=>openMetrics(true);$("#search-settings").onclick=openSearch;$("#search-results-link").onclick=openSearchResults;
  // a click on the dimmed backdrop (outside the dialog box) closes it, like Escape and ×
  $("#mw-dialog").addEventListener("click",e=>{const r=e.currentTarget.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)e.currentTarget.close();});["#structure-theory","#bottom-theory"].forEach(s=>$(s).onclick=showTheory);
  $("#reset-fit").onclick=()=>{state.result=null;setJob({state:state.dataset?"ready":"empty",message:"Fit cleared. Configure and train another model."});renderCharts();};
  $$('[data-config]').forEach(b=>b.onclick=()=>{$("#"+(b.dataset.config==="inputs"?"input-list":"output-list")).scrollIntoView({behavior:"smooth",block:"center"});});
  try{state=await api("/api/modeling/state");
    // after a reload, show the setup that produced the model on screen, not the defaults
    const r=state.result; if(r){selectedLib=r.library_id;selectedStructure=r.structure_id;}
    renderLibraries();if(state.dataset){inferVariables();if(r){chosenIn=[...r.inputs];chosenOut=[...r.outputs];for(const [k,v] of Object.entries(r.params||{}))paramsCache[`${r.library_id}/${r.structure_id}/${k}`]=v;renderParams();}renderVariableLists();$("#sample-time").value=r?r.Ts:defaultSampleTime(state.dataset);await loadData();}setJob(state.job);updateHeader();renderCharts();if(state.job.state==="searching")searchWatching=true;if(state.job.state==="fitting"||state.job.state==="searching")poll();}
  catch(e){setJob({state:"error",message:e.message});toast(`Workbench could not initialize: ${e.message}`);}
}

// ---------------------------------------------------------------- settings search (information criteria)
const MAX_COMBOS=120, DELAY_KEYS=["theta","nk","deadtime"];
let searchWatching=false;
function searchableParams(){return (structureObj()?.params||[]).filter(p=>p.group==="model");}
function rangeDefaults(p,cur){
  const Ts=Number($("#sample-time").value)||30;
  if(p.kind==="text") return {from:0,to:Math.max(60,3*Ts),step:Math.max(Ts,30)};   // dead time in seconds
  const lo=p.min??0, hi=p.max??99, c=Number(cur)||0;
  if(p.key==="order"&&c===0) return {from:Math.max(1,lo),to:Math.min(hi,8),step:1};
  if(c>=10) return {from:Math.max(lo,Math.round(c/2)),to:Math.min(hi,c*2),step:Math.max(1,Math.round(c/4))};
  const from=DELAY_KEYS.includes(p.key)?Math.max(lo,0):Math.max(lo,1);
  return {from,to:Math.min(hi,Math.max(c+2,from+2)),step:1};
}
function expandRange(from,to,step){const out=[];from=+from;to=+to;step=+step;if(![from,to,step].every(Number.isFinite)||step<=0||to<from)return null;for(let v=from;v<=to+1e-9&&out.length<=500;v+=step)out.push(+v.toFixed(6));return out;}
function searchGrid(){
  const grid={},problems=[];
  $$("#search-form [data-key]").forEach(row=>{
    if(!row.querySelector(".s-on").checked)return; const key=row.dataset.key,kind=row.dataset.kind,label=row.dataset.label;
    if(kind==="choice"){const v=[...row.querySelectorAll(".s-choice:checked")].map(x=>x.value);if(!v.length)problems.push(`${label}: tick at least one option.`);grid[key]=v;}
    else if(kind==="bool"){grid[key]=[false,true];}
    else{const [a,b,c]=[...row.querySelectorAll(".s-num")].map(x=>x.value),v=expandRange(a,b,c);
      if(!v||!v.length){problems.push(`${label}: use From ≤ To and a step above 0.`);grid[key]=[];}
      else{const p=searchableParams().find(q=>q.key===key);const bad=v.find(x=>(p.min!==undefined&&x<p.min)||(p.max!==undefined&&x>p.max));if(bad!==undefined)problems.push(`${label}: ${bad} is outside ${p.min} to ${p.max}.`);grid[key]=kind==="int"?v.map(x=>Math.round(x)):v.map(String);}}
  });
  const n=Object.values(grid).reduce((a,v)=>a*v.length,Object.keys(grid).length?1:0);
  return {grid,n,problems};
}
function updateSearchCount(){
  const {n,problems}=searchGrid(),msg=$("#search-count"),go=$("#search-start");
  const lib=libObj();
  if(problems.length){msg.textContent=problems[0];msg.className="mw-search-count bad";go.disabled=true;return;}
  if(!n){msg.textContent="Tick at least one setting to search.";msg.className="mw-search-count bad";go.disabled=true;return;}
  if(n>MAX_COMBOS){msg.textContent=`${n} combinations: the limit is ${MAX_COMBOS}. Narrow a range or untick a setting.`;msg.className="mw-search-count bad";go.disabled=true;return;}
  // seconds per fit and output, measured on an 8-hour file at about 1,000 samples (15 Dec 2026)
  const sec={"gekko/fopdt":0.7,"dompc/fopdt":2,"dompc/hammerstein":2.5}[`${lib?.id}/${selectedStructure}`]??0.05;
  const total=n*sec*Math.max(1,chosenOut.length), when=total<20?"a few seconds":total<90?`about ${Math.round(total/10)*10} s`:`about ${Math.round(total/60)} min`;
  msg.textContent=`${n} combination${n===1?"":"s"} to fit, ${when}.`;msg.className="mw-search-count";go.disabled=false;
}
function openSearch(){
  if(state.job.state==="searching"){stopSearch();return;}
  if(!state.dataset){toast("Upload a CSV first.");return;}
  if(!chosenIn.length||!chosenOut.length){toast("Choose at least one input and one output.");return;}
  const st=structureObj(),cur=paramValues(),body=$("#dialog-body");
  $("#dialog-title").textContent=`Search settings — ${libObj()?.name} ${st?.name}`;
  let rows="";
  for(const p of searchableParams()){
    const c=cur[p.key],on=p.kind!=="bool";
    let ctrl="";
    if(p.kind==="choice") ctrl=(p.choices||[]).map(ch=>`<label class="s-opt"><input type="checkbox" class="s-choice" value="${escapeHtml(ch[0])}" checked> ${escapeHtml(ch[1])}</label>`).join("");
    else if(p.kind==="bool") ctrl=`<span class="mw-muted">Tries both off and on</span>`;
    else {const d=rangeDefaults(p,c),unit=p.kind==="text"?" s":"";ctrl=`<label>From <input class="s-num" type="number" value="${d.from}" step="any"></label><label>To <input class="s-num" type="number" value="${d.to}" step="any"></label><label>Step <input class="s-num" type="number" value="${d.step}" step="any" min="0">${unit}</label>`;}
    rows+=`<div class="mw-search-row" data-key="${p.key}" data-kind="${p.kind}" data-label="${escapeHtml(p.label)}"><label class="s-name"><input type="checkbox" class="s-on" ${on?"checked":""}> ${escapeHtml(p.label)}<small>now ${escapeHtml(p.kind==="bool"?(c?"on":"off"):String(c))}</small></label><div class="s-ctrl">${ctrl}</div></div>`;
  }
  const outs=chosenOut.map(n=>`<option value="${escapeHtml(n)}">${escapeHtml(names[n]||n)} only</option>`).join("");
  body.innerHTML=`<p>Fits every combination of the ticked settings on the training data and ranks them by an information criterion. The other settings, the variables, the sample time and the split stay as they are now.</p>
    <form id="search-form" class="mw-search-form" onsubmit="return false">${rows||'<p class="mw-muted">This structure has no model settings to search.</p>'}
    <div class="mw-search-opts"><label>Rank by <select id="search-crit"><option value="AIC">AIC (Akaike)</option><option value="AICc">AICc (AIC corrected for small samples)</option><option value="BIC">BIC (Bayesian, stricter on size)</option></select></label>
    <label>Score <select id="search-target"><option value="">All outputs together</option>${outs}</select></label></div>
    <p class="mw-search-count" id="search-count"></p>
    <div class="mw-dialog-actions"><button type="button" class="btn" id="search-cancel">Cancel</button><button type="button" class="btn primary" id="search-start">Start search</button></div></form>`;
  $("#search-form").addEventListener("input",updateSearchCount);$("#search-form").addEventListener("change",updateSearchCount);
  // start within the limit: shorten the widest number range until the grid runs in reasonable time
  for(let guard=0;guard<60&&searchGrid().n>60;guard++){
    const sized=$$("#search-form [data-key]").filter(r=>r.querySelector(".s-on").checked&&r.querySelectorAll(".s-num").length)
      .map(r=>{const [a,b,c]=[...r.querySelectorAll(".s-num")];return {b,c,n:(expandRange(a.value,b.value,c.value)||[]).length};})
      .sort((x,y)=>y.n-x.n);
    if(!sized.length||sized[0].n<=2)break;
    sized[0].b.value=Number(sized[0].b.value)-Number(sized[0].c.value);
  }
  $("#search-cancel").onclick=()=>$("#mw-dialog").close();$("#search-start").onclick=startSearch;
  updateSearchCount();$("#mw-dialog").showModal();
}
async function startSearch(){
  const {grid,n,problems}=searchGrid();if(problems.length||!n||n>MAX_COMBOS)return;
  const body={...trainRequest(),grid,criterion:$("#search-crit").value,target:$("#search-target").value||null};
  if(!Number.isFinite(body.Ts)||body.Ts<=0){toast("Sample time must be greater than zero.");return;}
  try{await api("/api/modeling/search",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    $("#mw-dialog").close();searchWatching=true;setJob({state:"searching",message:`Searching ${n} combinations…`});poll();}
  catch(e){const m=$("#search-count");m.textContent=e.message;m.className="mw-search-count bad";}
}
async function stopSearch(){try{await api("/api/modeling/search/stop",{method:"POST",headers:{"Content-Type":"application/json"},body:"{}"});toast("Stopping after the current fit…");}catch(e){toast(e.message);}}
function searchStructure(s){const lib=state.libraries.find(l=>l.id===s.library);return {lib,st:lib?.structures.find(x=>x.id===s.structure)};}
function openSearchResults(){
  const s=state.search;if(!s){toast("No search has been run yet.");return;}
  const {lib,st}=searchStructure(s),plabel=k=>st?.params.find(p=>p.key===k)?.label||k;
  const keys=s.rows[0]?Object.keys(s.rows[0].settings):[];
  const ok=s.rows.filter(r=>r.score!==null&&r.score!==undefined).sort((a,b)=>a.score-b.score),bad=s.rows.filter(r=>r.score===null||r.score===undefined);
  const best=ok[0]?.score, crit=s.criterion+(s.target?` (${names[s.target]||s.target})`:"");
  // a fit far below zero means the free-run prediction runs away: say so instead of printing a huge number
  const fmtFit=v=>v===null||v===undefined?"—":v<-999?'<span class="mw-bad">diverges</span>':`${formatNumber(v)}%`;
  const unstable=r=>(r.notes||[]).some(n=>/unstable/i.test(n));
  const outHead=s.outputs.map(n=>`<th colspan="2">${escapeHtml(names[n]||n)}</th>`).join("");
  const outSub=s.outputs.map(()=>"<th>Train</th><th>Valid.</th>").join("");
  const showVal=v=>{const c=st?.params.find(p=>p.key===v[0])?.choices?.find(c=>String(c[0])===String(v[1]));return escapeHtml(c?c[1]:String(v[1]));};
  const row=(r,rank)=>`<tr class="${r.i===s.shown?"shown":""}"><td>${rank??"—"}</td>${keys.map(k=>`<td>${showVal([k,r.settings[k]])}</td>`).join("")}<td class="num">${r.k_total??"—"}</td><td class="num">${r.score===null||r.score===undefined?"—":r.score.toFixed(1)}</td><td class="num">${r.score===null||r.score===undefined?"—":(r.score-best).toFixed(1)}</td>${(r.fit_train||s.outputs.map(()=>null)).map((v,j)=>`<td class="num">${fmtFit(v)}</td><td class="num">${fmtFit(r.fit_val?.[j])}</td>`).join("")}<td class="act">${unstable(r)?'<span class="mw-bad" title="The identified model has poles outside the unit circle">Unstable</span> ':""}${r.ok&&r.i!==s.shown?`<button class="btn small" data-use="${r.i}">Show on trends</button>`:r.i===s.shown?'<span class="mw-on-trends">On trends</span>':""}</td></tr>${r.error?`<tr class="err"><td></td><td colspan="${keys.length+4+2*s.outputs.length}">${escapeHtml(r.error)}</td></tr>`:""}`;
  const status=s.state==="running"?`Running: ${s.done} of ${s.total} done.`:s.state==="stopped"?`Stopped after ${s.done} of ${s.total}.`:`${s.done} combinations fitted.`;
  $("#dialog-title").textContent=`Search results — ranked by ${s.criterion}`;
  $("#dialog-body").innerHTML=`<p><b>${escapeHtml(lib?.name||s.library)} · ${escapeHtml(st?.name||s.structure)}</b> · ${s.inputs.length} input${s.inputs.length>1?"s":""} · sample time ${s.Ts} s · ${status}</p>
    <p class="mw-muted">Lower ${escapeHtml(crit)} is better; Δ is the gap to the best. A gap under about 2 means no real difference, over 10 a clear one. k counts the fitted numbers (a dead time the search picks counts as one). The score uses the training period only, so check the validation fit too: on plant data AIC tends to favour models that are too large, and BIC is stricter.</p>
    <div class="mw-table-wrap"><table class="mw-search-table"><thead><tr><th rowspan="2">Rank</th>${keys.map(k=>`<th rowspan="2">${escapeHtml(plabel(k))}</th>`).join("")}<th rowspan="2">k</th><th rowspan="2">${escapeHtml(s.criterion)}</th><th rowspan="2">Δ</th>${outHead}<th rowspan="2"></th></tr><tr>${outSub}</tr></thead>
    <tbody>${ok.map((r,i)=>row(r,i+1)).join("")}${bad.map(r=>row(r,null)).join("")}</tbody></table></div>`;
  $$("#dialog-body [data-use]").forEach(b=>b.onclick=()=>useSearchRow(+b.dataset.use));
  if(!$("#mw-dialog").open)$("#mw-dialog").showModal();
}
function applySearchSetup(s,r){
  // put the setup on the left in step with the model now on the trends
  selectedLib=s.library;selectedStructure=s.structure;chosenIn=[...s.inputs];chosenOut=[...s.outputs];$("#sample-time").value=s.Ts;
  for(const [k,v] of Object.entries(r.settings))paramsCache[`${s.library}/${s.structure}/${k}`]=v;
  renderLibraries();renderVariableLists();
}
async function useSearchRow(i){
  const s=state.search,r=s.rows.find(x=>x.i===i);
  try{await api("/api/modeling/search/use",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({index:i})});
    applySearchSetup(s,r);$("#mw-dialog").close();await poll();await loadData();
    const st=searchStructure(s).st,lab=([k,v])=>{const p=st?.params.find(q=>q.key===k),c=p?.choices?.find(c=>String(c[0])===String(v));return `${p?.label||k} ${c?c[1].toLowerCase():v}`;};
    toast(`On the trends: ${Object.entries(r.settings).map(lab).join(", ")}.`);}
  catch(e){toast(e.message);}
}
init();
