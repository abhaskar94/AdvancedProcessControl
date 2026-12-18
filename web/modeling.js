import { LOGO } from "/web/logo.js";
import { cssVar, siteNav, watchLoop, wireTheme } from "/web/theme.js";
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
const ROLES = [["train", "Training"], ["val", "Validation"], ["test", "Test"]];
const ROLE_NAME = Object.fromEntries(ROLES);

let state = { libraries:[], dataset:null, result:null, job:{state:"empty"}, logs:[], search:null, prep_options:{filters:[], scalings:[]} };
let step = "setup";
let series = null;                 // raw series (Setup)
let pv = null;                     // prepared series at the sample time, raw and filtered (Prepare, Results)
let chosenIn = [], chosenOut = [], selectedLib = "gekko", selectedStructure = "fopdt";
let viewWindow = 0, viewEnd = null, timer = null, paramsCache = {}, toastTimer, previewTimer;
let filters = {};                  // name -> {type, value}
let periods = { train: [], val: [], test: [] };   // painted periods, [t0, t1] each
let rest = "val", brush = "train";

async function api(url, options) {
  const r = await fetch(url, options), body = await r.json();
  if (!r.ok || body.error) throw new Error(body.error || `Request failed (${r.status})`);
  return body;
}
const post = (url, body) => api(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
function toast(msg) { const t=$("#mw-toast"); t.textContent=msg; t.classList.add("on"); clearTimeout(toastTimer); toastTimer=setTimeout(()=>t.classList.remove("on"),3000); }
function escapeHtml(s){return String(s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"}[c]));}
function libObj() { return state.libraries.find(l=>l.id===selectedLib); }
function structureObj() { return libObj()?.structures.find(s=>s.id===selectedStructure); }
function selectedNames() { return [...new Set([...chosenIn,...chosenOut])]; }
function label(n) { return names[n] || n; }
const busy = () => state.job.state==="fitting" || state.job.state==="searching";

// ---------------------------------------------------------------- status and steps
function setJob(job) {
  state.job=job; const n=$("#fit-state"); n.textContent=job.message || job.state; n.className=`mw-state ${job.state}`;
  const sb=$("#search-settings"); sb.disabled=!state.dataset||job.state==="fitting"; sb.classList.toggle("stop",job.state==="searching");
  sb.innerHTML=job.state==="searching"?`Stop Search <small>${escapeHtml(job.message||"")}</small>`:"Search Settings";
  $("#search-results-link").hidden=!state.search; updateSteps(); updatePeriods();
}
function canPrepare() { return !!state.dataset && chosenIn.length>0 && chosenOut.length>0; }
function canResults() { return !!state.result || busy(); }
function updateSteps() {
  $$(".mw-steps [data-go]").forEach(b=>{
    const s=b.dataset.go; b.disabled=s==="prepare"?!canPrepare():s==="results"?!canResults():false;
    if(s===step)b.setAttribute("aria-current","step"); else b.removeAttribute("aria-current");
  });
  $("#to-prepare").disabled=!canPrepare();
}
function goStep(s) {
  if(s==="prepare"&&!canPrepare()){toast(!state.dataset?"No data loaded.":"No inputs or outputs selected.");return;}
  if(s==="results"&&!canResults()){toast("No model trained.");return;}
  step=s; document.body.dataset.step=s;
  $$(".mw-panel").forEach(p=>p.hidden=p.dataset.panel!==s);
  if(s!=="setup"&&!periods.train.length)defaultPeriods();
  if(s==="prepare"){renderFilters();renderParams();updatePeriods();}
  if(s==="results")renderResults();
  $("#inputs-sub").textContent=s==="setup"?"Experimental data":"Prepared data";
  $("#outputs-sub").textContent=s==="results"?"Prepared data and model prediction":s==="prepare"?"Prepared data":"Experimental data";
  updateSteps(); s==="setup"?loadData():loadPreview(); renderCharts();
}

// ---------------------------------------------------------------- view window
function makeWindows() {
  const host=$("#windows"), list=[[600,"10 min"],[1800,"30 min"],[3600,"1 h"],[14400,"4 h"],[43200,"12 h"],[0,"All"]];
  host.replaceChildren(...list.map(([v,text])=>{ const b=el("button",{text}); if(v===viewWindow)b.classList.add("on"); b.onclick=()=>{viewWindow=v; viewEnd=null; makeWindows(); refreshData();}; return b; }));
  $("#period-prev").onclick=()=>moveView(-1); $("#period-later").onclick=()=>moveView(1);
}
function viewSpan() { const d=state.dataset; const end=viewEnd??d.t1, span=viewWindow||Math.max(1,d.t1-d.t0); return [Math.max(d.t0,end-span), end]; }
function moveView(dir) { if(!state.dataset)return; const d=state.dataset; let span=Math.max(viewWindow||(d.t1-d.t0),1); const end=viewEnd??d.t1; viewEnd=Math.max(d.t0,Math.min(d.t1,end+dir*span*.75)); refreshData(); }
const refreshData = () => step==="setup"?loadData():loadPreview();

// ---------------------------------------------------------------- Setup: library, structure, variables
function renderLibraries() {
  const host=$("#library-list"); host.replaceChildren();
  if(!state.libraries.some(l=>l.id===selectedLib&&l.available)) selectedLib=state.libraries.find(l=>l.available)?.id || selectedLib;
  state.libraries.forEach(lib=>{
    const radio=el("input",{type:"radio",name:"library",value:lib.id}); radio.checked=lib.id===selectedLib; radio.disabled=!lib.available;
    const row=el("label",{class:"mw-lib",title:lib.available?lib.about:(lib.why||"Library not installed")});
    row.append(radio,el("span",{text:lib.name}),el("small",{text:lib.available?`v${lib.version}`:"Unavailable"}));
    radio.onchange=()=>{selectedLib=lib.id; selectedStructure=lib.structures.find(s=>!s.planned)?.id; renderStructures();}; host.append(row);
  });
  renderStructures();
}
function renderStructures() {
  const lib=libObj(), select=$("#structure-select"); select.replaceChildren();
  const groups=new Map(); (lib?.structures||[]).forEach(s=>{if(!groups.has(s.family)){const g=document.createElement("optgroup");g.label=s.family;groups.set(s.family,g);select.append(g);}
    const o=el("option",{value:s.id,text:s.planned?`${s.name} · not built`:s.name}); o.disabled=!!s.planned; groups.get(s.family).append(o);});
  if(!lib?.structures?.some(s=>s.id===selectedStructure&&!s.planned)) selectedStructure=lib?.structures.find(s=>!s.planned)?.id;
  select.value=selectedStructure||""; select.disabled=!select.options.length;
  select.onchange=()=>{selectedStructure=select.value; renderParams(); renderStructureAbout();};
  renderParams(); renderStructureAbout();
}
function renderStructureAbout() { $("#structure-about").textContent=structureObj()?.about||"No model structure selected."; }
function renderParams() {
  const host=$("#params-list"), st=structureObj(); host.replaceChildren();
  $("#model-name").textContent=st?`${libObj()?.name} · ${st.name}`:"—";
  if(!st?.params?.length){host.append(el("div",{class:"mw-muted",text:st?"No settings for this structure.":"No model structure selected."}));return;}
  st.params.forEach(p=>{
    const id=`p-${p.key}`, wrap=el("div",{class:"mw-param-row"}), lab=el("label",{for:id,text:p.label}); let input;
    const saved=paramsCache[`${selectedLib}/${selectedStructure}/${p.key}`]; const value=saved??p.default;
    if(p.kind==="choice") { input=el("select",{id}); (p.choices||[]).forEach(c=>input.append(el("option",{value:c[0],text:c[1]}))); input.value=value; }
    else if(p.kind==="bool") { input=el("input",{id,type:"checkbox"}); input.checked=!!value; }
    else input=el("input",{id,type:p.kind==="int"||p.kind==="float"?"number":"text",value});
    if(p.min!==undefined)input.min=p.min;if(p.max!==undefined)input.max=p.max;if(p.step!==undefined)input.step=p.step; if(p.help)input.title=p.help;
    input.onchange=()=>paramsCache[`${selectedLib}/${selectedStructure}/${p.key}`]=p.kind==="bool"?input.checked:input.value;
    wrap.append(lab,input);host.append(wrap);
  });
}
function usableColumns() { return (state.dataset?.columns||[]).filter(c=>!c.counter); }
function renderVariableLists() {
  for(const [type,hostId,sel] of [["in","#input-list",chosenIn],["out","#output-list",chosenOut]]){
    const host=$(hostId);host.replaceChildren(); const cols=usableColumns();
    if(!cols.length){host.textContent="No data loaded.";continue;}
    cols.forEach(c=>{
      const row=el("label",{title:c.constant?`${c.name}: constant in this file`:c.name}), cb=el("input",{type:"checkbox",value:c.name});cb.checked=sel.includes(c.name);cb.disabled=c.constant;
      cb.onchange=()=>{let arr=type==="in"?chosenIn:chosenOut; if(cb.checked){ if(arr.length>=5){cb.checked=false;toast("Five variables at most in each column.");return;} if((type==="in"?chosenOut:chosenIn).includes(c.name)){cb.checked=false;toast(`${c.name} is already an ${type==="in"?"output":"input"}.`);return;} arr.push(c.name);}else arr=arr.filter(n=>n!==c.name); if(type==="in")chosenIn=arr;else chosenOut=arr; updateSteps(); loadData();};
      row.append(cb,el("span",{text:names[c.name]?`${names[c.name]} · ${c.name}`:c.name}));host.append(row);
    });
  }
}
function inferVariables() {
  // first guesses only: setpoints as inputs, a product or outlet measurement as output
  const cols=usableColumns().filter(c=>!c.constant).map(c=>c.name);
  const pick=re=>cols.find(n=>re.test(n)&&!/^true_|_true$/i.test(n));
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
function renderDataFacts() {
  const d=state.dataset, host=$("#data-facts");
  const rows=d?[["File",`${escapeHtml(d.name)} · ${d.rows.toLocaleString()} rows`],["Period",`${fmtTime(d.t0)} – ${fmtTime(d.t1)}`],["Length",`${fmtDur(d.t1-d.t0)}, a row every ${+d.dt.toPrecision(3)} s`]]:[["File","None loaded"]];
  host.innerHTML=rows.map(([k,v])=>`<div><dt>${k}</dt><dd>${v}</dd></div>`).join("");
  $("#dataset-summary").textContent=d?`${d.name} · ${d.rows.toLocaleString()} rows`:"No data loaded";
}

// ---------------------------------------------------------------- Prepare: filters, scaling, periods
function renderFilters() {
  const host=$("#filter-list"), opts=state.prep_options.filters; host.replaceChildren();
  const vars=[...chosenIn.map(n=>[n,"U"]),...chosenOut.map(n=>[n,"Y"])];
  vars.forEach(([n,kind])=>{
    const f=filters[n]||{type:"none",value:""}, row=el("div",{class:"mw-filter-row"}), id=`f-${n}`;
    const sel=el("select",{id,"aria-label":`Filter for ${n}`}); opts.forEach(o=>sel.append(el("option",{value:o.id,text:o.name}))); sel.value=f.type;
    const num=el("input",{type:"number",min:"0",step:"any","aria-label":`Filter seconds for ${n}`}); num.value=f.value||"";
    const unit=el("span",{class:"mw-muted",text:"s"});
    const sync=()=>{const o=opts.find(x=>x.id===sel.value); num.disabled=!o?.param; num.title=o?.param?`${o.param} (s)`:""; unit.style.visibility=num.style.visibility=o?.param?"visible":"hidden";
      if(o?.param&&!(+num.value>0))num.value=Math.max(3*(+$("#sample-time").value||1),60);
      filters[n]={type:sel.value,value:o?.param?+num.value:null}; schedulePreview();};
    sel.onchange=sync; num.onchange=sync; num.oninput=()=>{if(+num.value>0){filters[n]={type:sel.value,value:+num.value};schedulePreview();}};
    row.append(el("label",{for:id,class:"mw-filter-name",title:n},[el("small",{text:kind}),document.createTextNode(" "+label(n))]),sel,num,unit);
    host.append(row);
    const o=opts.find(x=>x.id===sel.value); num.disabled=!o?.param; unit.style.visibility=num.style.visibility=o?.param?"visible":"hidden";
  });
}
function renderScaling() {
  const s=$("#scaling"); s.replaceChildren(...state.prep_options.scalings.map(o=>el("option",{value:o.id,text:o.name}))); if(!s.value)s.value="none";
}
function schedulePreview(){clearTimeout(previewTimer);previewTimer=setTimeout(loadPreview,250);}

// periods: painted ones plus the rest of the data, as the fit will see them
function defaultPeriods(){const d=state.dataset;if(!d)return;const f=+$("#split").value/100;periods={train:[[d.t0,d.t0+(d.t1-d.t0)*f]],val:[],test:[]};}
function merge(segs){const s=[...segs].sort((a,b)=>a[0]-b[0]),out=[];for(const g of s){const last=out.at(-1);if(last&&g[0]<=last[1])last[1]=Math.max(last[1],g[1]);else out.push([...g]);}return out;}
function subtract(segs,[a,b]){const out=[];for(const [x,y] of segs){if(y<=a||x>=b){out.push([x,y]);continue;}if(x<a)out.push([x,a]);if(y>b)out.push([b,y]);}return out.filter(([x,y])=>y-x>1e-6);}
function gaps(){const d=state.dataset;let free=[[d.t0,d.t1]];for(const r of ["train","val","test"])for(const g of periods[r])free=subtract(free,g);return free;}
function effective(){
  const out={train:periods.train.map(g=>[...g]),val:periods.val.map(g=>[...g]),test:periods.test.map(g=>[...g])};
  if(!state.dataset)return out; const free=gaps();
  if(rest==="val")out.val.push(...free); else if(rest==="test")out.test.push(...free);
  else if(rest==="split"){const total=free.reduce((a,[x,y])=>a+y-x,0);let need=total/2;
    for(const [x,y] of free){if(need<=1e-9){out.test.push([x,y]);continue;}if(y-x<=need){out.val.push([x,y]);need-=y-x;}else{out.val.push([x,x+need]);out.test.push([x+need,y]);need=0;}}}
  out.val=merge(out.val);out.test=merge(out.test);return out;
}
function paint(role,a,b,add){
  // training is one period and stays as painted; validation and test fill only the data outside it
  if(b-a<1e-6)return;
  let segs=[[a,b]];
  if(role==="train"){if(add)toast("Training is one continuous period.");periods.train=[[a,b]];}
  else{for(const g of periods.train)segs=segs.flatMap(s=>subtract([s],g));
    if(!segs.length){toast("That part is training. Repaint training to change it.");return;}}
  for(const r of ["train","val","test"])if(r!==role)for(const s of segs)periods[r]=subtract(periods[r],s);
  if(role!=="train")periods[role]=add?merge([...periods[role],...segs]):merge(segs);
  updatePeriods();renderCharts();
}
function updatePeriods(){
  const host=$("#period-list");if(!host||!state.dataset)return;
  const eff=effective(),Ts=+$("#sample-time").value||1;
  host.replaceChildren(...ROLES.map(([r,name])=>{
    const segs=eff[r],dur=segs.reduce((a,[x,y])=>a+y-x,0),n=Math.floor(dur/Ts),painted=periods[r].length;
    const row=el("div",{class:`mw-period-row${n<(r==="train"?20:3)&&(r==="train"||segs.length)?" warn":""}`});
    row.append(el("i",{class:`mw-band ${r}`}),el("b",{text:name}),
      el("span",{class:"num",text:segs.length?`${segs.length>1?segs.length+" parts · ":""}${fmtDur(dur)} · ${n.toLocaleString()} samples`:"None",title:segs.map(([x,y])=>`${fmtTime(x)} – ${fmtTime(y)}`).join("\n")}));
    if(r!=="train"&&painted){const x=el("button",{class:"mw-x",type:"button",title:`Clear the painted ${name.toLowerCase()} periods`,"aria-label":`Clear ${name} periods`,text:"×"});x.onclick=()=>{periods[r]=[];updatePeriods();renderCharts();};row.append(x);}
    return row;}));
  const ntrain=Math.floor((eff.train[0]?.[1]-eff.train[0]?.[0]||0)/Ts);
  $("#train-model").disabled=!state.dataset||busy()||ntrain<20;
  $("#train-model").title=ntrain<20?`Training has ${ntrain} samples; 20 at least.`:"";
}

// ---------------------------------------------------------------- data for the charts
async function loadData() {
  if(!state.dataset)return renderCharts();
  const [a,b]=viewSpan();
  try { series=await api(`/api/modeling/data?names=${encodeURIComponent(selectedNames().join(","))}&t0=${a}&t1=${b}`); renderCharts(); }
  catch(e){toast(e.message);}
}
async function loadPreview() {
  if(!state.dataset||step==="setup")return;
  const [a,b]=viewSpan(), Ts=+$("#sample-time").value;
  if(!(Ts>0))return;
  try { pv=await post("/api/modeling/preview",{names:selectedNames(),Ts,filters:activeFilters(),t0:a,t1:b}); renderCharts(); }
  catch(e){toast(e.message);}
}
function activeFilters(){const out={};for(const n of selectedNames()){const f=filters[n];if(f&&f.type!=="none")out[n]=f;}return out;}

// ---------------------------------------------------------------- charts
function renderCharts() {
  renderChartColumn("input-charts",chosenIn,"input"); renderChartColumn("output-charts",chosenOut,"output");
}
function renderChartColumn(id, vars, type) {
  const host=$("#"+id); host.replaceChildren();
  if(!vars.length){host.append(el("div",{class:"mw-chart-empty",text:!state.dataset?"No data loaded.":type==="input"?"No inputs selected.":"No outputs selected."}));return;}
  const r=state.result, showPred=step==="results"&&type==="output"&&r&&$("#show-predictions").checked;
  vars.forEach(key=>{
    const card=el("article",{class:"mw-chart"}), head=el("div",{class:"mw-chart-head"});
    head.append(el("span",{class:"mw-chart-title",text:label(key)}),el("span",{class:"mw-chart-unit",text:units[key]||""}),el("span",{class:"mw-chart-tag",text:key}));
    const filtered=step!=="setup"&&filters[key]&&filters[key].type!=="none";
    const legend=el("span",{class:"mw-chart-legend"});
    legend.innerHTML=`<span><i class="mw-swatch"></i>${filtered?"Filtered":"Measured"}</span>${filtered?'<span><i class="mw-swatch raw"></i>Raw</span>':""}${showPred?`<span><i class="mw-swatch pred"></i>Model (${escapeHtml(r.library)})</span>`:""}`;
    head.append(legend);
    const canvas=el("canvas",{"aria-label":`${label(key)} ${type} trend`});card.append(head,canvas);host.append(card);
    if(step==="prepare")wirePaint(canvas);
    requestAnimationFrame(()=>drawChart(canvas,key,type));
  });
}
const BAND = { train:"--band-train", val:"--band-val", test:"--band-test" };
function drawChart(canvas,key,type) {
  const dpr=window.devicePixelRatio||1, rect=canvas.getBoundingClientRect(); if(!rect.width||!rect.height)return;
  canvas.width=Math.round(rect.width*dpr);canvas.height=Math.round(rect.height*dpr);const c=canvas.getContext("2d");c.scale(dpr,dpr);
  const W=rect.width,H=rect.height,L=48,R=8,T=8,B=18, pw=W-L-R, ph=H-T-B;
  const prepd=step!=="setup"&&pv, t=prepd?pv.t:(series?.t||[]), y=prepd?pv.prep[key]:(series?.[key]||[]), raw=prepd?pv.raw[key]:null;
  const filtered=prepd&&filters[key]&&filters[key].type!=="none";
  const r=state.result, pred=step==="results"&&type==="output"&&$("#show-predictions").checked?r?.pred?.[key]:null, pt=r?.t;
  const vals=[]; for(const arr of [y,filtered?raw:null,pred])if(arr)for(const v of arr)if(Number.isFinite(v))vals.push(v);
  const [va,vb]=state.dataset?viewSpan():[0,1]; const xmin=t[0]??va, xmax=t.at(-1)??vb, xspan=Math.max(1e-9,xmax-xmin);
  canvas.__map={L,pw,xmin,xspan};
  if(!vals.length)return;
  let ymin=Math.min(...vals),ymax=Math.max(...vals);if(ymax-ymin<1e-9){ymax+=1;ymin-=1;}const pad=(ymax-ymin)*.12;ymin-=pad;ymax+=pad;
  const X=v=>L+(v-xmin)/xspan*pw;
  // the periods, as shaded bands with a strip along the top
  if(step!=="setup"&&state.dataset){const eff=effective();for(const [role] of ROLES)for(const [a,b] of eff[role]){
    const x1=Math.max(L,X(a)),x2=Math.min(W-R,X(b));if(x2<=x1)continue;c.fillStyle=cssVar(BAND[role]);
    c.globalAlpha=.13;c.fillRect(x1,T,x2-x1,ph);c.globalAlpha=.85;c.fillRect(x1,T,x2-x1,3);c.globalAlpha=1;}}
  const GRID=cssVar("--grid"),GRID2=cssVar("--grid-2"),AXIS=cssVar("--axis"),MEAS=cssVar("--meas"),PRED=cssVar("--pred");
  c.font="11px Segoe UI";c.textBaseline="middle";c.lineWidth=1;
  for(let i=0;i<3;i++){const yy=T+ph*i/2,val=ymax-(ymax-ymin)*i/2;c.strokeStyle=GRID;c.beginPath();c.moveTo(L,yy);c.lineTo(W-R,yy);c.stroke();c.fillStyle=AXIS;c.textAlign="right";c.fillText(formatNumber(val),L-5,yy);}
  for(let i=0;i<4;i++){const xx=L+pw*i/3,ti=xmin+xspan*i/3;c.strokeStyle=GRID2;c.beginPath();c.moveTo(xx,T);c.lineTo(xx,T+ph);c.stroke();c.fillStyle=AXIS;c.textAlign=i===0?"left":i===3?"right":"center";c.fillText(axisTime(ti),xx,T+ph+B/2);}
  if(filtered){c.globalAlpha=.32;drawLine(c,t,raw,MEAS,L,T,pw,ph,xmin,xmax,ymin,ymax);c.globalAlpha=1;}
  drawLine(c,t,y,MEAS,L,T,pw,ph,xmin,xmax,ymin,ymax,[],filtered?1.7:1.35);
  if(pred)drawLine(c,pt,pred,PRED,L,T,pw,ph,xmin,xmax,ymin,ymax,[6,3],1.8);
  // fit on the held-out periods, top right
  const oi=r?.outputs?.indexOf(key);
  if(pred&&oi>=0){const v=r.metrics.val?.[oi]?.fit,te=r.metrics.test?.[oi]?.fit;const parts=[];if(v!==null&&v!==undefined)parts.push(`Validation ${formatNumber(v)}%`);if(te!==null&&te!==undefined)parts.push(`Test ${formatNumber(te)}%`);
    if(parts.length){const txt=parts.join(" · ");c.font="11px Segoe UI";const w=c.measureText(txt).width+12;c.fillStyle=cssVar("--panel-2");c.fillRect(W-R-w,T+5,w,16);c.fillStyle=cssVar("--text");c.textAlign="right";c.fillText(txt,W-R-6,T+13);}}
}
function drawLine(c,tx,yy,color,L,T,pw,ph,xmin,xmax,ymin,ymax,dash=[],width=1.35){if(!tx||!yy)return;c.setLineDash(dash);c.beginPath();let on=false;for(let i=0;i<Math.min(tx.length,yy.length);i++){if(!Number.isFinite(yy[i])||tx[i]<xmin||tx[i]>xmax){on=false;continue;}const x=L+(tx[i]-xmin)/(xmax-xmin||1)*pw,y=T+(ymax-yy[i])/(ymax-ymin)*ph;if(!on){c.moveTo(x,y);on=true;}else c.lineTo(x,y);}c.strokeStyle=color;c.lineWidth=width;c.stroke();c.setLineDash([]);}
function formatNumber(v){if(v===null||v===undefined||v===""||!Number.isFinite(+v))return "—";const n=+v;return Math.abs(n)>=100? n.toFixed(0):Math.abs(n)>=10?n.toFixed(1):n.toFixed(2);}
function axisTime(t){if(state.dataset?.time_kind==="datetime")return new Date(t*1000).toLocaleTimeString([],{timeZone:"UTC",hour:"2-digit",minute:"2-digit"});const elapsed=t-(state.dataset?.t0||0);return `${Math.round(elapsed)}s`;}
function fmtTime(t){if(!Number.isFinite(+t))return "—";if(state.dataset?.time_kind==="datetime")return new Date(t*1000).toLocaleString([],{timeZone:"UTC",month:"short",day:"2-digit",hour:"2-digit",minute:"2-digit"});return `${(+t).toFixed(+(t%1?1:0))} s`;}
function fmtDur(s){s=Math.max(0,s);return s>=7200?`${(s/3600).toFixed(1)} h`:s>=120?`${Math.round(s/60)} min`:`${Math.round(s)} s`;}

// painting periods: drag replaces the brush's periods, Ctrl+drag (or Cmd+drag) adds one
function wirePaint(canvas){
  let start=null, sel=null;
  const tAt=e=>{const m=canvas.__map,r=canvas.getBoundingClientRect();if(!m)return null;const x=Math.max(m.L,Math.min(m.L+m.pw,e.clientX-r.left));return m.xmin+(x-m.L)/m.pw*m.xspan;};
  canvas.addEventListener("pointerdown",e=>{if(e.button!==0||!canvas.__map)return;start={t:tAt(e),x:e.clientX,add:e.ctrlKey||e.metaKey};canvas.setPointerCapture(e.pointerId);
    sel=el("div",{class:`mw-sel ${brush}`});canvas.parentElement.append(sel);});
  canvas.addEventListener("pointermove",e=>{if(!start||!sel)return;const r=canvas.getBoundingClientRect(),p=canvas.parentElement.getBoundingClientRect(),m=canvas.__map;
    const xa=Math.max(m.L,Math.min(m.L+m.pw,start.x-r.left)),xb=Math.max(m.L,Math.min(m.L+m.pw,e.clientX-r.left));
    sel.style.left=`${Math.min(xa,xb)+r.left-p.left}px`;sel.style.width=`${Math.abs(xb-xa)}px`;sel.style.top=`${r.top-p.top}px`;sel.style.height=`${r.height-18}px`;});
  const end=e=>{if(!start)return;const a=start.t,b=tAt(e),add=start.add,moved=Math.abs(e.clientX-start.x)>4;start=null;sel?.remove();sel=null;
    if(moved&&a!==null&&b!==null)paint(brush,Math.min(a,b),Math.max(a,b),add);};
  canvas.addEventListener("pointerup",end);canvas.addEventListener("pointercancel",()=>{start=null;sel?.remove();sel=null;});
}
function setBrush(r){brush=r;$$("#brush [data-role]").forEach(b=>{const on=b.dataset.role===r;b.classList.toggle("on",on);b.setAttribute("aria-checked",String(on));});}

// ---------------------------------------------------------------- upload, train, poll
async function onUpload(file) {
  if(!file)return;if(file.size>16*1024*1024){toast("CSV is larger than the 16 MB upload limit.");return;}
  setJob({state:"loading",message:"Reading CSV…"});
  try { const csv=await file.text(), body=await post("/api/modeling/upload",{name:file.name,csv});
    state.dataset=body.dataset;state.result=null;pv=null;viewEnd=null;viewWindow=0;filters={};periods={train:[],val:[],test:[]};
    $("#sample-time").value=defaultSampleTime(body.dataset);inferVariables();renderVariableLists();renderDataFacts();makeWindows();
    setJob({state:"ready",message:"Data loaded."});goStep("setup");toast(`Loaded ${body.dataset.rows.toLocaleString()} rows.`);
  } catch(e){setJob({state:state.dataset?"ready":"error",message:e.message});toast(e.message);}
  $("#csv-file").value="";
}
function paramValues() { const out={};(structureObj()?.params||[]).forEach(p=>{const x=$("#p-"+p.key);if(x)out[p.key]=p.kind==="bool"?x.checked:x.value;else if(paramsCache[`${selectedLib}/${selectedStructure}/${p.key}`]!==undefined)out[p.key]=paramsCache[`${selectedLib}/${selectedStructure}/${p.key}`];});return out; }
function trainRequest(){
  const d=state.dataset,eff=effective();
  return {library:selectedLib,structure:selectedStructure,inputs:chosenIn,outputs:chosenOut,train:eff.train[0],val:eff.val,test:eff.test,
    Ts:+$("#sample-time").value,filters:activeFilters(),scaling:$("#scaling").value||"none",
    prediction_horizon:+$("#prediction-horizon").value,control_horizon:+$("#control-horizon").value,params:paramValues(),step_horizon:Math.min(3600,Math.max(600,d.t1-d.t0))};
}
async function train() {
  if(!state.dataset)return;const body=trainRequest();
  if(!body.inputs.length||!body.outputs.length){toast("No inputs or outputs selected.");return;}
  if(!(body.Ts>0)){toast("Sample time must be above zero.");return;}
  try {await post("/api/modeling/train",body);state.result=null;setJob({state:"fitting",message:"Fitting…"});goStep("results");poll();}
  catch(e){toast(e.message);}
}
async function poll(){clearTimeout(timer);try{const s=await api("/api/modeling/state");const was=state.job.state;state.result=s.result;state.logs=s.logs||[];state.search=s.search;setJob(s.job);
  if(s.job.state==="searching"){if($("#mw-dialog").open&&$("#dialog-title").textContent.startsWith("Search results"))openSearchResults();timer=setTimeout(poll,1200);return;}
  if(s.job.state==="fitting"){timer=setTimeout(poll,1200);return;}
  if(searchWatching){searchWatching=false;const r=s.search?.rows.find(x=>x.i===s.search.shown);if(r)applySearchSetup(s.search,r);if(s.search)openSearchResults();}
  if(s.job.state==="error"&&was==="fitting"){toast(s.job.message);goStep("prepare");return;}
  if(state.result&&step!=="results")goStep("results");else{renderResults();renderCharts();}}
  catch(e){setJob({state:"error",message:e.message});}}

// ---------------------------------------------------------------- Results
function renderResults(){
  const r=state.result;
  $("#results-hint").textContent=r?`${r.library} · ${r.structure}`:busy()?"Fitting…":"No model trained";
  const mf=$("#model-facts"),ft=$("#fit-table");
  $("#save-model").disabled=!r||!!r.control_model?.error;
  if(!r){mf.innerHTML=`<div><dt>Model</dt><dd>${busy()?"Fitting…":"None"}</dd></div>`;ft.innerHTML=`<p class="mw-muted">${busy()?escapeHtml(state.job.message||"Fitting…"):"No model trained."}</p>`;return;}
  const st=state.libraries.find(l=>l.id===r.library_id)?.structures.find(s=>s.id===r.structure_id);
  const settings=Object.entries(r.params||{}).filter(([k])=>!st||st.params.find(q=>q.key===k)?.group==="model").map(([k,v])=>{const p=st?.params.find(q=>q.key===k),c=p?.choices?.find(c=>String(c[0])===String(v));return `${escapeHtml(p?.label||k)} ${escapeHtml(c?c[1]:String(v))}`;}).join("<br>")||"—";
  const fl=Object.entries(r.prep?.filters||{}).map(([n,f])=>{const o=state.prep_options.filters.find(x=>x.id===f.type);return `${escapeHtml(n)}: ${escapeHtml(o?.name||f.type)}${f.value?` ${f.value} s`:""}`;}).join("<br>")||"None";
  const dur=segs=>(segs||[]).reduce((a,[x,y])=>a+y-x,0);
  const per=[["Training",r.train?[r.train]:[]],["Validation",r.val],["Test",r.test]].map(([n,s])=>`${n} ${s?.length?fmtDur(dur(s)):"none"}`).join("<br>");
  const sc=state.prep_options.scalings.find(x=>x.id===(r.prep?.scaling||"none"))?.name||"None";
  mf.innerHTML=[["Model",`${escapeHtml(r.library)} · ${escapeHtml(r.structure)}`],["Settings",settings],["Sample time",`${r.Ts} s`],["Filters",fl],["Scaling",escapeHtml(sc)],["Periods",per],["For control",controlFact(r)],["Fitted in",`${r.seconds} s`]].map(([k,v])=>`<div><dt>${k}</dt><dd>${v}</dd></div>`).join("");
  const m=r.metrics, cell=(set,i,rawset)=>{const v=m[set]?.[i]?.fit,rv=rawset&&m[rawset]?m[rawset][i]?.fit:undefined;return `<td class="num${v===null||v===undefined?"":v<0?" fit-bad":v<50?" fit-poor":""}">${fmtFit(v)}${rv!==undefined&&rv!==null?`<small>raw ${fmtFit(rv)}</small>`:""}</td>`;};
  const hasV=(r.val||[]).length,hasT=(r.test||[]).length;
  ft.innerHTML=`<table class="mw-fit-table"><thead><tr><th>Output</th><th>Training</th>${hasV?"<th>Validation</th>":""}${hasT?"<th>Test</th>":""}</tr></thead><tbody>${r.outputs.map((n,i)=>`<tr><th title="${escapeHtml(n)}">${escapeHtml(label(n))}</th>${cell("train",i)}${hasV?cell("val",i,"val_raw"):""}${hasT?cell("test",i,"test_raw"):""}</tr>`).join("")}</tbody></table>
    <p class="mw-muted mw-note">Fit %: 100 = perfect, 0 = no better than the mean. Amber: below 50. Red: below 0. ${Object.keys(r.prep?.filters||{}).length?"Raw: against the unfiltered data.":""}</p>`;
}
function controlFact(r){
  const c=r.control_model;
  if(!c)return "—";
  if(c.error)return `<span class="mw-bad">${escapeHtml(c.error)}</span>`;
  const k=c.check||{},form=c.kind==="ss"?"State space":"Transfer functions";
  if(k.linearised)return `${form}, ${k.states} states<br>Linearised at the training mean: ${(k.match||[]).map(v=>v===null?"—":`${formatNumber(v)}%`).join(", ")} match`;
  if(k.warning)return `<span class="mw-bad">${escapeHtml(k.warning)}</span>`;
  return `${form}, ${k.states} states${k.stable?"":", unstable"}`;
}
function defaultModelName(r){
  const d=new Date(),p=n=>String(n).padStart(2,"0");
  return `${r.library} ${r.structure} · ${r.outputs.join(", ")} · ${p(d.getDate())}/${p(d.getMonth()+1)} ${p(d.getHours())}:${p(d.getMinutes())}`;
}
function openSave(){
  const r=state.result;if(!r){toast("No model trained.");return;}
  if(r.control_model?.error){toast(r.control_model.error);return;}
  $("#dialog-title").textContent="Save model";
  $("#dialog-body").innerHTML=`<form id="save-form" class="mw-save-form" onsubmit="return false">
    <label for="save-name">Name</label><input id="save-name" maxlength="120" value="${escapeHtml(defaultModelName(r))}">
    <p class="mw-muted">Saved as a library-neutral model file: ${escapeHtml(controlFact(r).replace(/<[^>]+>/g," "))}. Sample time ${r.Ts} s: the controller makes one move every ${r.Ts} s.</p>
    <p class="mw-save-msg" id="save-msg" role="status"></p>
    <div class="mw-dialog-actions"><button type="button" class="btn" id="save-cancel">Cancel</button><button type="submit" class="btn primary" id="save-go">Save</button></div></form>`;
  $("#save-cancel").onclick=()=>$("#mw-dialog").close();
  $("#save-form").onsubmit=async e=>{e.preventDefault();const name=$("#save-name").value.trim();
    if(!name){$("#save-msg").textContent="A name is needed.";return;}
    try{const b=await post("/api/modeling/save",{name});
      $("#save-form").innerHTML=`<p class="mw-save-msg ok">Saved: <b>${escapeHtml(b.model.name)}</b></p>
        <div class="mw-dialog-actions"><a class="btn" href="/api/models/${b.model.id}" download>Download file</a><a class="btn primary" href="/simulation?model=${b.model.id}">Open in Simulation testing ›</a></div>`;}
    catch(err){$("#save-msg").textContent=err.message;}};
  $("#mw-dialog").showModal();$("#save-name").select();
}
const fmtFit=v=>v===null||v===undefined?"—":v<-999?'<span class="mw-bad">diverges</span>':`${formatNumber(v)}%`;

function showTheory(){const s=structureObj();$("#dialog-title").textContent=s?`${s.name} — theory & equations`:"Model Theory & Governing Equations";
  $("#dialog-body").innerHTML=`<p>A dynamic model from the chosen inputs to the measured outputs, fitted on the training period and run freely over every period.</p>
    ${s?`<p>${escapeHtml(s.about)}</p><h3>Model structure</h3><p><code>${escapeHtml(s.name)}</code> · ${s.linear?"Linear model":"Nonlinear model"} · ${escapeHtml(s.family)}</p>`:""}
    <h3>Reading the trends</h3><ul><li>Blue: measured (filtered when a filter is set; the faint line is the raw data). Orange dashed: the model's free-run prediction.</li><li>Green band: training. Yellow: validation. Purple: test.</li><li>Validation compares model settings; test is a final check on data no choice was based on.</li><li>A good fit inside the training range can still fail after a large operating change.</li></ul>`;$("#mw-dialog").showModal();}
function paramTable(r){
  const lab=p=>!p?"Whole model":p[1]===null||p[1]===undefined?`${r.outputs[p[0]]}`:`${r.outputs[p[0]]} ← ${r.inputs[p[1]]}`;
  const groups=new Map();
  for(const row of r.table||[]){const k=lab(row.pair);if(!groups.has(k))groups.set(k,[]);groups.get(k).push(row);}
  let html='<div class="mw-table-wrap"><table class="mw-params-table"><thead><tr><th>Parameter</th><th>Value</th><th>Note</th></tr></thead><tbody>';
  for(const [k,rows] of groups){html+=`<tr class="grp"><th colspan="3">${escapeHtml(k)}</th></tr>`;
    for(const row of rows)html+=`<tr><td>${escapeHtml(row.name)}</td><td class="num">${row.value===null||row.value===undefined?escapeHtml(row.text||"—"):escapeHtml(sig(row.value))}</td><td>${escapeHtml(row.note||"")}</td></tr>`;}
  return html+"</tbody></table></div>";
}
function sig(v){const a=Math.abs(v);return a!==0&&(a<1e-3||a>=1e5)?v.toExponential(3):(+v.toPrecision(4)).toString();}
function openMetrics(){if(!state.result){toast("No model trained.");return;}const r=state.result,body=$("#dialog-body");$("#dialog-title").textContent="Model details";
  const rows=r.outputs.map((n,i)=>{const a=r.metrics.train[i],b=r.metrics.val[i],c=r.metrics.test?.[i];return `<tr><th>${escapeHtml(label(n))}</th><td>${fmtFit(a?.fit)}</td><td>${fmtFit(b?.fit)}</td><td>${formatNumber(b?.rmse)} ${escapeHtml(units[n]||"")}</td><td>${fmtFit(c?.fit)}</td><td>${formatNumber(c?.rmse)} ${escapeHtml(units[n]||"")}</td></tr>`;}).join("");
  body.innerHTML=`<p><b>${escapeHtml(r.library)} · ${escapeHtml(r.structure)}</b> · ${r.seconds} s · sample time ${r.Ts} s</p><div class="mw-table-wrap"><table><thead><tr><th>Output</th><th>Training fit</th><th>Validation fit</th><th>Validation RMSE</th><th>Test fit</th><th>Test RMSE</th></tr></thead><tbody>${rows}</tbody></table></div>${r.notes?.length?`<h3>Fit notes</h3><ul>${r.notes.map(x=>`<li>${escapeHtml(x)}</li>`).join("")}</ul>`:""}<h3>Parameters and gains</h3>${paramTable(r)}`;
  $("#mw-dialog").showModal();}

// ---------------------------------------------------------------- start
async function init(){
  $("#mw-logo").innerHTML=LOGO; $("#site-nav").outerHTML=siteNav("modeling"); wireTheme(); watchLoop();
  makeWindows();
  $("#split").oninput=()=>{$("#split-value").textContent=`${$("#split").value}%`;const d=state.dataset;if(!d)return;const b=d.t0+(d.t1-d.t0)*$("#split").value/100;
    periods.val=subtract(periods.val,[d.t0,b]);periods.test=subtract(periods.test,[d.t0,b]);periods.train=[[d.t0,b]];updatePeriods();renderCharts();};
  $("#rest").value=rest;$("#rest").onchange=()=>{rest=$("#rest").value;updatePeriods();renderCharts();};
  $$("#brush [data-role]").forEach(b=>b.onclick=()=>setBrush(b.dataset.role));setBrush("train");
  $("#sample-time").onchange=()=>{updatePeriods();loadPreview();};
  $("#csv-file").onchange=e=>onUpload(e.target.files[0]);$("#train-model").onclick=train;$("#show-predictions").onchange=renderCharts;window.addEventListener("resize",renderCharts);
  $("#review-metrics").onclick=openMetrics;$("#save-model").onclick=openSave;$("#search-settings").onclick=openSearch;$("#search-results-link").onclick=openSearchResults;
  $$("[data-go]").forEach(b=>b.addEventListener("click",()=>goStep(b.dataset.go)));$("#to-prepare").onclick=()=>goStep("prepare");
  // a click on the dimmed backdrop (outside the dialog box) closes it, like Escape and ×
  $("#mw-dialog").addEventListener("click",e=>{const r=e.currentTarget.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)e.currentTarget.close();});$("#structure-theory").onclick=showTheory;
  window.addEventListener("themechange",renderCharts);
  try{state=await api("/api/modeling/state");
    renderScaling();
    // after a reload, show the setup that produced the model, not the defaults
    const r=state.result; if(r){selectedLib=r.library_id;selectedStructure=r.structure_id;}
    renderLibraries();renderDataFacts();
    if(state.dataset){inferVariables();$("#sample-time").value=defaultSampleTime(state.dataset);
      if(r){chosenIn=[...r.inputs];chosenOut=[...r.outputs];for(const [k,v] of Object.entries(r.params||{}))paramsCache[`${r.library_id}/${r.structure_id}/${k}`]=v;renderParams();
        $("#sample-time").value=r.Ts;filters={...(r.prep?.filters||{})};$("#scaling").value=r.prep?.scaling||"none";
        if(r.train){periods={train:[r.train],val:(r.val||[]).map(g=>[...g]),test:(r.test||[]).map(g=>[...g])};rest="none";$("#rest").value="none";}}
      renderVariableLists();}
    setJob(state.job);if(state.job.state==="searching")searchWatching=true;
    goStep(r||busy()?"results":"setup");
    if(busy())poll();}
  catch(e){setJob({state:"error",message:e.message});toast(`Workbench could not start: ${e.message}`);}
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
    if(!row.querySelector(".s-on").checked)return; const key=row.dataset.key,kind=row.dataset.kind,lab=row.dataset.label;
    if(kind==="choice"){const v=[...row.querySelectorAll(".s-choice:checked")].map(x=>x.value);if(!v.length)problems.push(`${lab}: no option ticked.`);grid[key]=v;}
    else if(kind==="bool"){grid[key]=[false,true];}
    else{const [a,b,c]=[...row.querySelectorAll(".s-num")].map(x=>x.value),v=expandRange(a,b,c);
      if(!v||!v.length){problems.push(`${lab}: From must be at most To, and Step above 0.`);grid[key]=[];}
      else{const p=searchableParams().find(q=>q.key===key);const bad=v.find(x=>(p.min!==undefined&&x<p.min)||(p.max!==undefined&&x>p.max));if(bad!==undefined)problems.push(`${lab}: ${bad} is outside ${p.min} to ${p.max}.`);grid[key]=kind==="int"?v.map(x=>Math.round(x)):v.map(String);}}
  });
  const n=Object.values(grid).reduce((a,v)=>a*v.length,Object.keys(grid).length?1:0);
  return {grid,n,problems};
}
function updateSearchCount(){
  const {n,problems}=searchGrid(),msg=$("#search-count"),go=$("#search-start");
  const lib=libObj();
  if(problems.length){msg.textContent=problems[0];msg.className="mw-search-count bad";go.disabled=true;return;}
  if(!n){msg.textContent="No setting ticked.";msg.className="mw-search-count bad";go.disabled=true;return;}
  if(n>MAX_COMBOS){msg.textContent=`${n} combinations: the limit is ${MAX_COMBOS}.`;msg.className="mw-search-count bad";go.disabled=true;return;}
  // seconds per fit and output, measured on an 8-hour file at about 1,000 samples (15 Dec 2026)
  const sec={"gekko/fopdt":0.7,"dompc/fopdt":2,"dompc/hammerstein":2.5}[`${lib?.id}/${selectedStructure}`]??0.05;
  const total=n*sec*Math.max(1,chosenOut.length), when=total<20?"a few seconds":total<90?`about ${Math.round(total/10)*10} s`:`about ${Math.round(total/60)} min`;
  msg.textContent=`${n} combination${n===1?"":"s"} to fit, ${when}.`;msg.className="mw-search-count";go.disabled=false;
}
function openSearch(){
  if(state.job.state==="searching"){stopSearch();return;}
  if(!state.dataset){toast("No data loaded.");return;}
  if(!chosenIn.length||!chosenOut.length){toast("No inputs or outputs selected.");return;}
  const st=structureObj(),cur=paramValues(),body=$("#dialog-body");
  $("#dialog-title").textContent=`Search settings — ${libObj()?.name} ${st?.name}`;
  let rows="";
  for(const p of searchableParams()){
    const c=cur[p.key],on=p.kind!=="bool";
    let ctrl="";
    if(p.kind==="choice") ctrl=(p.choices||[]).map(ch=>`<label class="s-opt"><input type="checkbox" class="s-choice" value="${escapeHtml(ch[0])}" checked> ${escapeHtml(ch[1])}</label>`).join("");
    else if(p.kind==="bool") ctrl=`<span class="mw-muted">Off and on</span>`;
    else {const d=rangeDefaults(p,c),unit=p.kind==="text"?" s":"";ctrl=`<label>From <input class="s-num" type="number" value="${d.from}" step="any"></label><label>To <input class="s-num" type="number" value="${d.to}" step="any"></label><label>Step <input class="s-num" type="number" value="${d.step}" step="any" min="0">${unit}</label>`;}
    rows+=`<div class="mw-search-row" data-key="${p.key}" data-kind="${p.kind}" data-label="${escapeHtml(p.label)}"><label class="s-name"><input type="checkbox" class="s-on" ${on?"checked":""}> ${escapeHtml(p.label)}<small>now ${escapeHtml(p.kind==="bool"?(c?"on":"off"):String(c))}</small></label><div class="s-ctrl">${ctrl}</div></div>`;
  }
  const outs=chosenOut.map(n=>`<option value="${escapeHtml(n)}">${escapeHtml(label(n))} only</option>`).join("");
  body.innerHTML=`<p>Every combination of the ticked settings, fitted on the training period and ranked by an information criterion. Variables, sample time, periods, filters and scaling stay as set.</p>
    <form id="search-form" class="mw-search-form" onsubmit="return false">${rows||'<p class="mw-muted">No model settings to search for this structure.</p>'}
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
  if(!(body.Ts>0)){toast("Sample time must be above zero.");return;}
  try{await post("/api/modeling/search",body);
    $("#mw-dialog").close();searchWatching=true;setJob({state:"searching",message:`Searching ${n} combinations…`});poll();}
  catch(e){const m=$("#search-count");m.textContent=e.message;m.className="mw-search-count bad";}
}
async function stopSearch(){try{await post("/api/modeling/search/stop",{});toast("Stopping after the current fit…");}catch(e){toast(e.message);}}
function searchStructure(s){const lib=state.libraries.find(l=>l.id===s.library);return {lib,st:lib?.structures.find(x=>x.id===s.structure)};}
function openSearchResults(){
  const s=state.search;if(!s){toast("No search run yet.");return;}
  const {lib,st}=searchStructure(s),plabel=k=>st?.params.find(p=>p.key===k)?.label||k;
  const keys=s.rows[0]?Object.keys(s.rows[0].settings):[];
  const ok=s.rows.filter(r=>r.score!==null&&r.score!==undefined).sort((a,b)=>a.score-b.score),bad=s.rows.filter(r=>r.score===null||r.score===undefined);
  const best=ok[0]?.score, crit=s.criterion+(s.target?` (${label(s.target)})`:"");
  const unstable=r=>(r.notes||[]).some(n=>/unstable/i.test(n));
  const outHead=s.outputs.map(n=>`<th colspan="2">${escapeHtml(label(n))}</th>`).join("");
  const outSub=s.outputs.map(()=>"<th>Train</th><th>Valid.</th>").join("");
  const showVal=v=>{const c=st?.params.find(p=>p.key===v[0])?.choices?.find(c=>String(c[0])===String(v[1]));return escapeHtml(c?c[1]:String(v[1]));};
  const row=(r,rank)=>`<tr class="${r.i===s.shown?"shown":""}"><td>${rank??"—"}</td>${keys.map(k=>`<td>${showVal([k,r.settings[k]])}</td>`).join("")}<td class="num">${r.k_total??"—"}</td><td class="num">${r.score===null||r.score===undefined?"—":r.score.toFixed(1)}</td><td class="num">${r.score===null||r.score===undefined?"—":(r.score-best).toFixed(1)}</td>${(r.fit_train||s.outputs.map(()=>null)).map((v,j)=>`<td class="num">${fmtFit(v)}</td><td class="num">${fmtFit(r.fit_val?.[j])}</td>`).join("")}<td class="act">${unstable(r)?'<span class="mw-bad" title="Poles outside the unit circle">Unstable</span> ':""}${r.ok&&r.i!==s.shown?`<button class="btn small" data-use="${r.i}">Show on trends</button>`:r.i===s.shown?'<span class="mw-on-trends">On trends</span>':""}</td></tr>${r.error?`<tr class="err"><td></td><td colspan="${keys.length+4+2*s.outputs.length}">${escapeHtml(r.error)}</td></tr>`:""}`;
  const status=s.state==="running"?`Running: ${s.done} of ${s.total} done.`:s.state==="stopped"?`Stopped after ${s.done} of ${s.total}.`:`${s.done} combinations fitted.`;
  $("#dialog-title").textContent=`Search results — ranked by ${s.criterion}`;
  $("#dialog-body").innerHTML=`<p><b>${escapeHtml(lib?.name||s.library)} · ${escapeHtml(st?.name||s.structure)}</b> · ${s.inputs.length} input${s.inputs.length>1?"s":""} · sample time ${s.Ts} s · ${status}</p>
    <p class="mw-muted">Lower ${escapeHtml(crit)} is better; Δ is the gap to the best. A gap under about 2: no real difference; over 10: a clear one. k: the number of fitted values (a dead time the search picks counts as one). The score uses the training period only; on plant data AIC tends to favour models that are too large, and BIC is stricter.</p>
    <div class="mw-table-wrap"><table class="mw-search-table"><thead><tr><th rowspan="2">Rank</th>${keys.map(k=>`<th rowspan="2">${escapeHtml(plabel(k))}</th>`).join("")}<th rowspan="2">k</th><th rowspan="2">${escapeHtml(s.criterion)}</th><th rowspan="2">Δ</th>${outHead}<th rowspan="2"></th></tr><tr>${outSub}</tr></thead>
    <tbody>${ok.map((r,i)=>row(r,i+1)).join("")}${bad.map(r=>row(r,null)).join("")}</tbody></table></div>`;
  $$("#dialog-body [data-use]").forEach(b=>b.onclick=()=>useSearchRow(+b.dataset.use));
  if(!$("#mw-dialog").open)$("#mw-dialog").showModal();
}
function applySearchSetup(s,r){
  // put the setup in step with the model now on the trends
  selectedLib=s.library;selectedStructure=s.structure;chosenIn=[...s.inputs];chosenOut=[...s.outputs];$("#sample-time").value=s.Ts;
  for(const [k,v] of Object.entries(r.settings))paramsCache[`${s.library}/${s.structure}/${k}`]=v;
  renderLibraries();renderVariableLists();
}
async function useSearchRow(i){
  const s=state.search,r=s.rows.find(x=>x.i===i);
  try{await post("/api/modeling/search/use",{index:i});
    applySearchSetup(s,r);$("#mw-dialog").close();await poll();
    const st=searchStructure(s).st,lab=([k,v])=>{const p=st?.params.find(q=>q.key===k),c=p?.choices?.find(c=>String(c[0])===String(v));return `${p?.label||k} ${c?c[1].toLowerCase():v}`;};
    toast(`On the trends: ${Object.entries(r.settings).map(lab).join(", ")}.`);}
  catch(e){toast(e.message);}
}
init();
