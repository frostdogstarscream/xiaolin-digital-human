(() => {
"use strict";
const q = (selector, root=document) => root.querySelector(selector);
const qa = (selector, root=document) => Array.from(root.querySelectorAll(selector));
const content = q("#content");
const paths = {
  preview:"M4 4h16a1 1 0 0 1 1 1v11a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1ZM9 21h6m-3-4v4M10 8l5 2.5-5 2.5Z",
  config:"M3 6h9m4 0h5M3 12h3m4 0h11M3 18h11m4 0h3M16 6a2 2 0 1 1-4 0 2 2 0 1 1 4 0ZM10 12a2 2 0 1 1-4 0 2 2 0 1 1 4 0ZM18 18a2 2 0 1 1-4 0 2 2 0 1 1 4 0Z",
  versions:"m12 3 10 5-10 5L2 8Zm-10 9 10 5 10-5M2 16l10 5 10-5",
  gates:"M4 5h4m8 0h4v16H4V5Zm4-2h8v4H8Zm0 11 3 3 5-6",
  play:"M7 4.5 19 12 7 19.5Z", pause:"M9 5v14m6-14v14", plus:"M12 5v14M5 12h14",
  exit:"M10 4H5a1 1 0 0 0-1 1v14a1 1 0 0 0 1 1h5m5-4 4-4-4-4M9 12h10",
  reload:"M20 6v5h-5M4 18v-5h5m11-2A8 8 0 0 0 6 6m-2 7a8 8 0 0 0 14 5",
  local:"M3 4h18v12H3zM9 20h6m-3-4v4m-5-8h3",
  menu:"M3 6h18M3 12h18M3 18h18", x:"M6 6l12 12M6 18 18 6",
  arrow:"m9 6 6 6-6 6", down:"m6 9 6 6 6-6", back:"M5 5v6h6M5 11a8 8 0 1 1 3 8",
  chat:"M5 4h14q2 0 2 2v10q0 2-2 2h-8l-6 3v-3q-2 0-2-2V6q0-2 2-2Zm3 5h8m-8 4h5",
  send:"M4 12 12 4l8 8m-8-8v16",
  check:"m4 12 5 5L20 6",
  layers:"M3 7h4m10 0h4M3 17h4m10 0h4M6 4v16M18 4v16M10 8v8m4-10v12",
  nod:"M20 12a8 8 0 1 1-16 0 8 8 0 1 1 16 0ZM9 10h.1M15 10h.1m-6 4q3 3 6 0",
  hand:"M8 12V5a1.5 1.5 0 0 1 3 0v6-8a1.5 1.5 0 0 1 3 0v8-6a1.5 1.5 0 0 1 3 0v7-4a1.5 1.5 0 0 1 3 0v7a7 7 0 0 1-7 7c-5 0-6-3-10-9a1.8 1.8 0 0 1 3-2l2 3Z",
  stop:"M6 6h12v12H6Z",
  lock:"M5 10h14v11H5zm3 0V7a4 4 0 0 1 8 0v3m-4 4v3",
  info:"M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0Zm-9-1v5m0-9v.1",
  tool:"m12 3 8 4v9l-8 5-8-5V7zm-8 4 8 5 8-5m-8 5v9",
  book:"M12 6q-5-4-10-1v14q5-3 10 1 5-4 10-1V5q-5-3-10 1Zm0 0v14",
  clock:"M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 6v6l4 2",
  pen:"M4 15 16 3l5 5L9 20l-6 1Zm10-10 5 5M4 15l5 5",
  trash:"M4 6h16m-12 0V3h8v3M6 6l1 15h10l1-15m-8 4v7m4-7v7",
};
function icon(id) {
  return `<svg aria-hidden="true" class="svg" fill="${["play","stop"].includes(id) ? "currentColor" : "none"}" stroke="currentColor" stroke-width="${id==="pause" ? "3" : "1.75"}" stroke-linejoin="round" stroke-linecap="round" viewBox="0 0 24 24"><path d="${paths[id]}"/></svg>`;
}
function safe(x) {
  return String(x ?? "").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
}
function options(dict, value) {
  return Object.entries(dict).map(([k,v])=>`<option value="${safe(k)}" ${value===k?"selected":""}>${safe(v)}</option>`).join("");
}
const labels = {
  preview:"交互预览", config:"角色配置", versions:"版本与日志", gates:"验收演练",
};
const profiles = {host:"授权访客",guest:"普通访客",kiosk:"受限展厅"};
const models = {"flash-replay":"千问 Flash","seed-replay":"豆包 Seeduplex"};
const looks = {amber:"琥珀橙",cyan:"青蓝色",iris:"鸢尾紫"};
const voices = {bright:"明亮",soft:"柔和",clear:"清澈"};
const tools = {guide:"展厅导览",schedule:"场次查询",consult:"业务咨询"};
const kinds = {faq:"问答库", tool:"工具", memory:"记忆检索", knowledge:"知识检索"};
const events = {ask:"提问", delivery:"交付", create:"新建", connect:"连接", disconnect:"断开", stage:"准备版本",
  activate:"切换版本", start:"启动",stop:"停用",rollback:"回滚",boot:"初始化"};
const results = {...kinds,ok:"完成",saved:"已写入记忆",skipped:"未写入",forbidden:"权限不足",timeout:"超时",
  cancelled:"已取消",failed:"失败",unavailable:"不可用"};
const errs = {
  invalid:"请检查字段长度、重复的知识条目或不支持的内容。仅可输入虚构资料。",
  unauthorized:"本地访问已失效，请从工作台启动器重新进入。",
  conflict:"版本已改变、配置未修改或编号已存在。请检查后重试。",
  retired:"本次会话已结束或配置已更新，请刷新后重新提问。",
  forbidden:"该体验身份或角色未获授权。",unavailable:"本地资源不可用，请检查工作台文件。",
  timeout:"本地处理超时，请重试。",too_large:"资料过大，请缩短后再试。"
};

qa("[data-icon]").forEach(el=>el.innerHTML=icon(el.dataset.icon));
let source = location.hash.slice(1);
if (source) {
  history.replaceState(null,"","/");
  sessionStorage.setItem("studio-key",source);
}
const access = source || sessionStorage.getItem("studio-key");
let snapshot, role, session, stage, chatJob, toastTime, replayResult, paneObserver;
let view = "preview", identity = "host", dirty = false, creating = false, busy = false;
let epoch = 0;
const current = () => snapshot.roles.find(r=>r.role===role);
const iconBtn = (id,s,svg,cls="")=>`<button id="${id}" class="${cls}" type="button">${icon(svg)}${s}</button>`;
const badge = running => `<span class="badge ${running?"on":""}"><i></i>${running?"运行中":"已停用"}</span>`;
const smallFace = look => `<span class="face" data-look="${safe(look)}"><studio-portrait look="${safe(look)}"></studio-portrait></span>`;
const roleName = r => r.spec?.name || r.role;
const profile = r => `<div class="title"><h1>${safe(roleName(r))}</h1>${badge(r.running)}<span class="version">v${safe(r.current)}</span></div>`;

function notify(text, error=false) {
  const toast = q("#toast");
  clearTimeout(toastTime);
  toast.textContent = text;
  toast.classList.toggle("bad", error);
  toast.hidden = false;
  toastTime = setTimeout(()=>{toast.hidden=true;}, error ? 6500 : 3200);
}

async function api(op, data={}, opts={}) {
  if (!access) throw new Error(errs.unauthorized);
  let response;
  try {
    response = await fetch("/api/"+op,{method:"POST",headers:{"X-Studio":access,"Content-Type":"application/json"},
      body:JSON.stringify(data),credentials:"omit",redirect:"error",cache:"no-store",...opts});
  } catch (err) {
    if (err.name === "AbortError") throw err;
    throw new Error("本机工作台连接已断开，请重新启动。");
  }
  const body=await response.json();
  if (!response.ok) {
    const err = new Error(errs[body.error] || "本机请求未完成。");
    err.code = body.error;
    throw err;
  }
  return body;
}
function notice(err) {
  if (err.name !== "AbortError") notify(err.message || "操作未完成",true);
}
function locked(fn) {
  return async (...args) => {
    if (busy) return;
    busy=true;
    try { return await fn(...args); }
    catch(err) {notice(err);}
    finally {busy=false;}
  };
}
function confirmWith(title, message, label="确认") {
  const dlg=q("#dialog");
  q("#dialogHeading").textContent=title;
  q("#dialogBody").textContent=message;
  q("#dialogAction").textContent=label;
  dlg.returnValue="";
  dlg.showModal();
  return new Promise(resolve=>{
    dlg.onclose=()=>resolve(dlg.returnValue==="yes");
  });
}
const mayLeave=()=> !dirty || confirmWith("放弃本次修改？","未保存的内容会丢失。当前运行版本保持不变。","放弃修改");
function menu(show) {
  q("#rail").classList.toggle("shown",show);
  q("#veil").hidden=!show;
  q("#openRail").setAttribute("aria-expanded",String(show));
  q("#main").inert=show;
  q("#rail").inert=!show && matchMedia("(max-width:850px)").matches;
  if (show) q("#hideRail").focus();
}
q("#openRail").onclick=()=>menu(true);
q("#hideRail").onclick=q("#veil").onclick=()=>menu(false);
document.addEventListener("keydown",e=>{if(e.key==="Escape"&&!q("#veil").hidden)menu(false);});
matchMedia("(max-width:850px)").addEventListener("change",()=>menu(false));

function navigation() {
  q("#section").textContent=creating?"新建角色":labels[view];
  q("#nav").innerHTML=Object.entries(labels).map(([id,v])=>
    `<button data-view="${id}" ${view===id?'aria-current="page"':""}>${icon(id)}${v}${id==="gates"?'<span class="guard-dot"></span>':""}</button>`).join("");
  q("#roles").innerHTML=snapshot.roles.map(r=>`
    <button data-role="${safe(r.role)}" ${role===r.role&&!creating?'aria-current="true"':""}>
      ${r.spec?smallFace(r.spec.look):`<span class="face unavailable">${icon("info")}</span>`}<span>${safe(roleName(r))}</span>
      <i class="dot ${r.running?"on":""}" title="${r.running?"运行中":"已停用"}"></i>
    </button>`).join("");
  qa("[data-view]").forEach(b=>b.onclick=()=>go(b.dataset.view));
  qa("#roles button").forEach(b=>b.onclick=()=>go("preview",b.dataset.role));
  q("#new").disabled=snapshot.roles.length>=snapshot.max_roles;
}
async function refreshData() {
  snapshot=await api("snapshot");
  if(!current()) role=snapshot.roles[0]?.role;
}
// Session revocation must also reach separate browser profiles, which
// cannot share a BroadcastChannel. A closed watch invalidates its preview.
let monitor=null;
function watchLease(scope) {
  return new Promise(resolve=>{
    const ws=new WebSocket("ws://"+location.host+"/watch");
    monitor=ws;
    const timeout=setTimeout(()=>{resolve(false);ws.close();},6000);
    ws.onopen=()=>{
      if(ws!==monitor||session!==scope)return ws.close();
      ws.send(JSON.stringify({proof:access,scope}));
    };
    ws.onmessage=e=>{
      clearTimeout(timeout);
      resolve(e.data==="ready" && ws===monitor && session===scope);
    };
    ws.onclose=()=>{
      clearTimeout(timeout);
      resolve(false);
      if(ws===monitor && session===scope)stalePreview();
    };
  });
}
function retire() {
  epoch++;
  paneObserver?.disconnect();
  paneObserver=null;
  if(stage) stage.release();
  stage=null;
  if(chatJob) chatJob.abort();
  chatJob=null;
  const old=session;
  session=null;
  const ws=monitor;
  monitor=null;
  if(ws?.readyState===WebSocket.OPEN)ws.close();
  if(old) return api("disconnect",old).catch(()=>{});
}
// Broadcast only the identity and monotonic revision of a committed change.
// No tickets or answers travel between windows. The host still checks each turn.
const changes=typeof BroadcastChannel==="function" ? new BroadcastChannel("studio-versions") : null;
const revisions=new Map();
function announce(row) {
  changes?.postMessage({role:row.role,revision:row.revision});
}
function stalePreview() {
  retire();
  content.innerHTML=`<div class="ended"><h1>会话已结束</h1><p>角色已更新，或本机会话已断开。</p>
    ${iconBtn("reopen","重新打开","reload","primary")}</div>`;
  q("#reopen").onclick=()=>go("preview",role);
}
changes?.addEventListener("message",({data})=>{
  if(!data || typeof data.role!=="string" || !Number.isSafeInteger(data.revision))return;
  revisions.set(data.role, Math.max(data.revision, revisions.get(data.role)||0));
  if(!snapshot || data.role!==role || data.revision<=current()?.revision)return;
  if(view==="preview")stalePreview();
  if(view==="config" && !creating)notify("另一个窗口更新了角色。此处的修改已保留，请核对后再操作。");
});
async function render(next=view,selected=role,create=false) {
  menu(false);
  if (snapshot) await retire();
  await refreshData();
  view=next;
  role=selected && snapshot.roles.some(x=>x.role===selected)?selected:role;
  creating=create || !current();
  if(creating) view="config";
  else if(!current().spec && view!=="gates") view="versions";
  dirty=false;
  navigation();
  const row=current();
  if(view==="preview") {
    if(revisions.get(role)>row.revision)stalePreview();
    else await preview(row);
  }
  if(view==="config") configure(row);
  if(view==="versions") await versions(row);
  if(view==="gates") gates();
  window.scrollTo(0,0);
}
const go=locked(async (v,r=role,create=false)=>{
  if(await mayLeave()) await render(v,r,create);
});
q("#new").onclick=()=>go("config",role,true);
q("#refresh").onclick=()=>go(view,role,creating);
q("#exit").onclick=locked(async()=>{
  if(!await confirmWith("退出工作台？",dirty?"未保存的修改将丢失。已保存的版本会保留在本机。":"将结束本次离线服务，已保存的版本会保留在本机。","退出工作台")) return;
  dirty=false;
  await retire();
  await api("exit");
  sessionStorage.removeItem("studio-key");
  document.body.innerHTML='<div class="ended"><h1>工作台已关闭</h1><p>可以关闭此页。下次使用时请重新启动离线工作台。</p></div>';
});
window.addEventListener("pagehide",()=>{
  if(session) api("disconnect",session,{keepalive:true}).catch(()=>{});
});
window.addEventListener("pageshow",e=>{
  if(e.persisted && view==="preview")stalePreview();
});
window.addEventListener("beforeunload",e=>{if(dirty){e.preventDefault();e.returnValue="";}});

function actionButton(r) {
  return iconBtn("toggle",r.running?"停用":"启动",r.running?"stop":"play");
}
function bindToggle(row) {
  q("#toggle").onclick=locked(async()=>{
    const verb=row.running?"stop":"start";
    if(row.running&&!await confirmWith("停用"+roleName(row)+"？","将结束该虚构角色的当前会话。其他角色继续运行。","停用")) return;
    announce(await api(verb,{role:row.role,revision:row.revision}));
    await render();
    notify(row.running?"已停用该角色":"角色已启动");
  });
}
async function preview(row) {
  const s=row.spec;
  content.innerHTML=`
    <div class="heading">
      <div>${profile(row)}
      <p>${safe(models[s.model])} 事件回放<span class="sep">·</span>${safe(voices[s.voice])}音色配置<span class="sep">·</span>${s.fay_dialogue?"Fay 模拟问答":"本地知识问答"}</p></div>
      <div class="actions">${actionButton(row)}${iconBtn("edit","编辑角色","config","primary")}</div>
    </div>
    <div class="work">
      <div class="card rig"></div>
      <div class="card talk">
        <div class="subhead"><h2>${icon("chat")}对话测试</h2>
          <div class="select"><select id="identity" aria-label="模拟访客身份">${options(profiles,identity)}</select>${icon("down")}</div></div>
        <div id="thread" aria-live="polite" aria-label="本次对话"></div>
        <div id="inputArea"></div>
      </div>
    </div>
    <p class="footnote">${icon("info")}虚构角色离线演练。口型使用固定样本，回答来自本机资料。未连接麦克风、在线模型或发布服务。</p>`;
  bindToggle(row);
  q("#edit").onclick=()=>go("config");
  stage=new StudioStage(q(".rig"),s,snapshot.pose,icon);
  const picker=q("#identity");
  picker.onchange=locked(async()=>{
    identity=picker.value;
    await render();
  });
  const thread=q("#thread");
  let pinned=true;
  thread.addEventListener("scroll",()=>{
    pinned=thread.scrollHeight-thread.scrollTop-thread.clientHeight<8;
  });
  paneObserver=new ResizeObserver(()=>{
    if(pinned)thread.scrollTop=thread.scrollHeight;
  });
  paneObserver.observe(thread);
  if(!row.running) {
    picker.disabled=true;
    thread.innerHTML=`<div class="empty">${icon("stop")}<h3>角色已停用</h3><p>本地口型样本仍可预览。启动后即可对话。</p></div>`;
    return;
  }
  const connecting=epoch;
  const live=await api("connect",{role:row.role,version:row.current,profile:identity});
  if(connecting!==epoch) {
    await api("disconnect",{role:row.role,version:row.current,ticket:live.ticket}).catch(()=>{});
    return;
  }
  session={role:row.role,version:row.current,ticket:live.ticket};
  const ready=await watchLease(session).catch(()=>false);
  if(connecting!==epoch)return;
  if(!ready)return stalePreview();
  thread.innerHTML=`<div class="desc">${identity==="kiosk"?"受限展厅仅可查询公开资料。":"本次会话"} · ${safe(live.id)}</div>
    <div class="reply">${smallFace(s.look)}<div><div class="speaker">${safe(s.name)}<span>角色介绍</span></div>
      <div class="bubble">${safe(s.intro)}</div></div></div>`;
  const suggestions=[...s.articles.map(x=>x[0]).slice(0,3)];
  if(!suggestions.length) suggestions.push("你是谁");
  q("#inputArea").innerHTML=`
    <div class="suggestions">${suggestions.map((v,i)=>`<button data-ask="${i}" title="${safe(v)}">${safe(v)}</button>`).join("")}</div>
    <form id="composer">
      <textarea id="question" aria-label="输入测试问题" placeholder="输入问题，按 Enter 发送" maxlength="500" rows="2"></textarea>
      <div class="compose-row">
        <div class="tool-list">
          ${live.tools.map(k=>`<button type="button" data-tool="${k}">${icon("tool")}${tools[k]}</button>`).join("")}
          ${live.memory?`<button type="button" id="recall" title="按输入内容查询该访客记忆">${icon("clock")}查记忆</button>`:""}
          ${live.tools.length||live.memory?"":'<small>仅公开问答</small>'}
        </div>
        <button class="primary" type="submit" id="send" aria-label="发送问题">${icon("send")}</button>
      </div>
    </form>
    <div class="talk-meta"><span id="status">${live.memory?"回复显示后可写入记忆":"访客记忆已关闭"}</span>
      <button class="text" id="clear" title="清空本页，保留已交付记忆">${icon("reload")}新会话</button>
    </div>`;
  const area=q("#question");
  const submit=q("#send");
  q("#clear").onclick=()=>go("preview");
  const scope=session, activeEpoch=epoch;
  let serial=0;
  const update=loading=>{
    area.disabled=loading;
    qa("[data-tool],[data-ask],#recall").forEach(btn=>btn.disabled=loading);
    submit.setAttribute("aria-label",loading?"打断回复":"发送问题");
    submit.innerHTML=icon(loading?"stop":"send");
  };
  async function ask(text,tool=null,recall=false) {
    if(!session||epoch!==activeEpoch)return;
    if(chatJob) {
      const job=chatJob;
      job.abort();
      try { await api("interrupt",{...scope,serial}); }
      catch(e){notice(e);}
      return;
    }
    text=text.trim();
    if(!text) {notify("请先输入要查询的内容。");area.focus();return;}
    const abort=new AbortController();
    chatJob=abort;
    update(true);
    const pending=document.createElement("div");
    const prompt=recall?"查记忆 · "+text:tool?tools[tool]:text;
    thread.insertAdjacentHTML("beforeend",`<div class="bubble me">${safe(prompt)}</div>`);
    pending.className="reply";
    pending.innerHTML=`${smallFace(s.look)}<div class="waiting">正在查阅…</div>`;
    thread.append(pending);
    pinned=true;
    thread.scrollTop=thread.scrollHeight;
    area.value="";
    const valid=()=>!abort.signal.aborted && epoch===activeEpoch && session===scope;
    try {
      const result=await api("ask",{...scope,question:text,tool,recall,serial:++serial},{signal:abort.signal});
      if(!valid())return;
      if(result.role!==scope.role||result.version!==scope.version)return stalePreview();
      const check=await api("present",{...scope,turn:result.turn},{signal:abort.signal});
      if(!valid())return;
      if(check.show!==true)return stalePreview();
      pending.innerHTML=`${smallFace(s.look)}<div><div class="speaker">${safe(s.name)}
        <span>${result.speaker==="fay"?"Fay 模拟":"本地"} · ${kinds[result.source]}</span></div>
        <div class="bubble">${safe(result.text)}</div>
        <div class="meta">${result.citations?result.citations+" 条依据 · ":""}${result.elapsed_ms.toFixed(1)} ms</div></div>`;
      pinned=true;
      thread.scrollTop=thread.scrollHeight;
      const receipt=q("#status");
      const visible=await new Promise(resolve=>{
        const cancel=()=>resolve(false);
        abort.signal.addEventListener("abort",cancel,{once:true});
        requestAnimationFrame(()=>requestAnimationFrame(()=>{
          abort.signal.removeEventListener("abort",cancel);
          const bounds=thread.getBoundingClientRect(), bubble=pending.getBoundingClientRect();
          resolve(document.visibilityState==="visible" && pending.isConnected &&
            bubble.bottom>Math.max(bounds.top,0) && bubble.top<Math.min(bounds.bottom,innerHeight));
        }));
      });
      if(!valid())return;
      if(!visible) {
        receipt.textContent="未在可见区交付，未写入记忆";
        return;
      }
      const outcome=await api("delivered",{...scope,turn:result.turn});
      if(valid())receipt.textContent=outcome.status==="saved"?"已写入当前访客记忆":"本轮未写入记忆";
    } catch(err) {
      if(valid()){
        if(err.code==="retired")return stalePreview();
        pending.innerHTML=`<span class="warn">${safe(err.message)}</span>`;
        thread.scrollTop=thread.scrollHeight;
      }
    } finally {
      if(activeEpoch===epoch&&chatJob===abort) {
        if(abort.signal.aborted) pending.textContent="已打断";
        chatJob=null;
        update(false);
        if(matchMedia("(pointer:fine)").matches)area.focus();
      }
    }
  }
  qa("[data-ask]").forEach(btn=>btn.onclick=()=>ask(suggestions[+btn.dataset.ask]));
  qa("[data-tool]").forEach(btn=>btn.onclick=()=>ask(tools[btn.dataset.tool],btn.dataset.tool));
  if(q("#recall"))q("#recall").onclick=()=>ask(area.value||suggestions[0],null,true);
  q("#composer").onsubmit=e=>{e.preventDefault();ask(area.value);};
  area.onkeydown=e=>{
    if(e.key==="Enter"&&!e.shiftKey&&!e.isComposing){e.preventDefault();ask(area.value);}
  };
}

const blank = () => ({
  role:"studio-",name:"",intro:"",wake:"",look:"iris",voice:"clear",model:"flash-replay",
  speed:100,mouth:100,memory:false,fay_persona:false,fay_dialogue:false,fay_tools:false,tools:{},articles:[]
});
function configure(row) {
  const s=creating?blank():(row.next||row.spec);
  const field=(name,label,len,attributes="")=>`<label>${label}<input name="${name}" required maxlength="${len}" value="${safe(s[name])}" ${attributes}></label>`;
  const select=(n,label,values)=>`<label>${label}<select name="${n}">${options(values,s[n])}</select></label>`;
  const range=(n,label,min,max)=>`<label class="range">${label}<output id="out-${n}">${s[n]}%</output>
    <input name="${n}" type="range" min="${min}" max="${max}" value="${s[n]}"></label>`;
  const toggle=(n,label,desc)=>`<label class="switch"><span>${label}<small>${desc}</small></span>
    <input type="checkbox" name="${n}" ${s[n]?"checked":""}></label>`;
  content.innerHTML=`
    <form id="editor">
      <div class="heading">
        <div>${creating?"<h1>新建虚构角色</h1>":profile(row)}
          <p>${creating?"从空知识库和最少权限开始，保存后可单独启动。":
             row.next?"正在编辑待验证版本 v"+row.staged+"。当前 v"+row.current+" 保持不变。":
             row.staged?"待验证版本未通过校验。这里显示的是当前版本，保存后会另建一个版本。":
             "保存为独立版本，再从版本页切换。当前角色不受影响。"}</p></div>
        <div class="actions"><button type="button" id="cancel">取消</button>
          <button class="primary" type="submit">${icon("check")}${creating?"创建角色":"保存新版本"}</button></div>
      </div>
      <div class="config-grid">
        <div class="form-groups">
        <fieldset class="card">
          <h2>${icon("config")}角色与形象</h2>
          <div class="pair">
            ${field("name","角色名称",16,'placeholder="例如 鸢尾"')}
            ${field("role","角色编号",31,creating?'pattern="studio-[a-z][a-z0-9\\x2d]{1,23}" title="studio- 后接 2 至 24 位小写字母、数字或短横线，以字母开始"':"readonly")}
          </div>
          <small>编号使用 studio- 前缀，后接 2 至 24 位小写英文、数字或短横线，以字母开始。创建后固定。</small>
          <div class="pair">${field("wake","唤醒词",12,'placeholder="例如 你好鸢尾"')}${select("look","本地形象",looks)}</div>
          <label>角色介绍与离线人设<textarea name="intro" rows="3" maxlength="160" placeholder="用一句话介绍虚构角色和服务范围" required>${safe(s.intro)}</textarea></label>
        </fieldset>
        <fieldset class="card">
          <h2>${icon("layers")}模型与声音</h2>
          <div class="pair">${select("model","模型事件样本",models)}${select("voice","音色标识",voices)}</div>
          <div class="pair">${range("speed","语速参数",80,120)}${range("mouth","口型幅度",60,140)}</div>
          <small>模型与音色仅保存本地标识。语速和口型幅度应用于静音样本。</small>
        </fieldset>
        <fieldset class="card">
          <div class="split"><h2>${icon("book")}独立问答库</h2>${iconBtn("addArticle","添加问答","plus","compact")}</div>
          <small>每个版本独立建库，最多 24 条。请仅使用虚构内容，不要填写私密资料。</small>
          <div id="articles"></div>
        </fieldset>
        <fieldset class="card">
          <h2>${icon("tool")}业务工具</h2>
          <small>仅向已授权访客开放。留空的工具会停用，不连接外部服务。</small>
          ${Object.entries(tools).map(([k,v])=>`<label>${v}<input maxlength="240" name="tool-${k}" value="${safe(s.tools[k])}" placeholder="输入模拟答复以启用此工具"></label>`).join("")}
        </fieldset>
        <fieldset class="card">
          <h2>${icon("gates")}记忆与 Fay</h2>
          ${toggle("memory","访客记忆","只保留授权访客已交付的普通回复。关闭后保留已有记录。")}
          ${toggle("fay_persona","Fay 人设","通过本地 Fay 契约读取角色设定")}
          ${toggle("fay_dialogue","Fay 对话","启用后由 Fay 模拟端口作为唯一回答方")}
          ${toggle("fay_tools","Fay 工具","通过本地模拟端口调用本角色已授权工具")}
        </fieldset>
        </div>
        <div class="edit-preview"><div class="card rig"></div>
          <small>形象、口型幅度和语速的本地预览</small></div>
      </div>
    </form>`;
  const form=q("#editor"), controls=form.elements;
  function newEntry([question,answer]) {
    q("#articles").insertAdjacentHTML("beforeend",`
      <div class="article">
        <div><input required aria-label="知识问题" placeholder="问题" maxlength="80" value="${safe(question)}">
          <textarea rows="2" required aria-label="知识答案" maxlength="480" placeholder="回答">${safe(answer)}</textarea></div>
        <button type="button" title="移除此问答" aria-label="移除此问答" class="icon">${icon("trash")}</button>
      </div>`);
    const article=q("#articles").lastElementChild;
    q("button",article).onclick=()=>{
      article.remove();dirty=true;q("#addArticle").disabled=false;
    };
    q("#addArticle").disabled=qa(".article").length>=24;
    return article;
  }
  s.articles.forEach(newEntry);
  q("#addArticle").onclick=()=>{
    const article=newEntry(["",""]);
    dirty=true;
    q("input",article).focus();
  };
  const value=k=>controls.namedItem(k).value.trim();
  const demo=()=>{
    const data={look:value("look"),mouth:+value("mouth"),speed:+value("speed")};
    if(stage)stage.release();
    stage=new StudioStage(q(".rig"),data,snapshot.pose,icon);
  };
  demo();
  form.oninput=e=>{
    const k=e.target.name;
    if(!k && e.target.type==="range")return;
    dirty=true;
    if(k==="speed"||k==="mouth") {
      q("#out-"+k).value=value(k)+"%";
      stage.spec[k]=+value(k);
      if(!stage.active)stage.paint(stage.point);
    }
    if(k==="look")demo();
  };
  q("#cancel").onclick=()=>go("preview");
  const save=locked(async()=>{
    const spec=blank();
    for(const k of ["role","name","wake","intro","model","voice","look"])spec[k]=value(k);
    for(const k of ["speed","mouth"])spec[k]=+value(k);
    for(const k of ["memory","fay_persona","fay_dialogue","fay_tools"])spec[k]=controls.namedItem(k).checked;
    for(const k of Object.keys(tools))if(value("tool-"+k))spec.tools[k]=value("tool-"+k);
    spec.articles=qa(".article").map(el=>[q("input",el).value.trim(),q("textarea",el).value.trim()]);
    const texts=[spec.name,spec.wake,spec.intro,...Object.values(spec.tools),...spec.articles.flat()];
    if(texts.some(x=>!x||/[\r\n]/.test(x))) throw new Error("每个字段需填写非空的单段文字，请去掉换行。");
    const normalized=spec.articles.map(([x])=>x.normalize("NFKC").toLowerCase().replace(/\s+/g," ").replace(/[。?! ]+$/g,""));
    if(new Set(normalized).size!==normalized.length)throw new Error("知识问题重复，请合并后再保存。");
    if(creating&&snapshot.roles.some(x=>x.role===spec.role))throw new Error("该编号已使用，请换一个。");
    if(!creating&&JSON.stringify(spec)===JSON.stringify(row.spec))throw new Error("请先修改配置。");
    const created=creating;
    const result=created?await api("create",{spec}):await api("stage",{role,revision:row.revision,spec});
    dirty=false;
    await render("versions",result.role);
    notify(created?"角色已创建，点击启动即可测试":"已保存 v"+result.staged+"，当前版本保持不变。");
  });
  form.onsubmit=e=>{e.preventDefault();save();};
}

const dateTime = utc => {
  const d=new Date(utc);
  return d.toLocaleDateString("zh-CN",{month:"2-digit",day:"2-digit"})+" "+d.toLocaleTimeString("zh-CN",{hour12:false});
};
async function versions(row) {
  const data=await api("details",{role:row.role});
  if(data.revision!==row.revision)throw new Error(errs.conflict);
  const status=n=> n===row.current?"当前版本":n===row.previous?"可回滚":n===row.staged?"待验证":"历史版本";
  const target=v=>v===row.staged?iconBtn("activate","切换至 v"+v,"check","primary compact"):
    v===row.previous?iconBtn("rollback","回滚到 v"+v,"back","compact"):"";
  const fields={name:"名称",wake:"唤醒词",intro:"角色介绍",look:"形象",voice:"音色",speed:"语速",mouth:"口型",
    model:"模型",memory:"访客记忆",fay_dialogue:"Fay 对话",fay_persona:"Fay 人设",fay_tools:"Fay 工具",
    tools:"工具",articles:"问答库"};
  const changes=row.next&&row.spec?Object.keys(fields).filter(k=>JSON.stringify(row.next[k])!==JSON.stringify(row.spec[k]))
    .map(k=>fields[k]):[];
  const queryEvents=data.events.filter(e=>e.operation==="ask");
  const fault=data.versions.some(x=>x.unavailable);
  const canSwitch=data.versions.some(x=>!x.unavailable && (x.version===row.staged||x.version===row.previous));
  const repair=!row.spec?
    "当前版本未通过校验，已暂停新会话。"+(canSwitch?"请选择下方可用的本地版本。":"没有可切换的版本，请保留工作区并检查该角色的备份。"):
    "部分版本未通过校验，已禁用相应操作。当前版本仍可正常使用。";
  content.innerHTML=`
    <div class="heading"><div>${profile(row)}<p>当前配置摘要 <span class="mono">${row.digest||"不可用"}</span> · ${row.sessions} 个连接</p></div>
      <div class="actions">${row.spec||row.running?actionButton(row):""}${row.spec?iconBtn("edit","编辑角色","pen","primary"):""}</div></div>
    <div class="card block">
      <div class="split"><h2>${icon("versions")}本地版本</h2>${row.spec?iconBtn("preview","交互预览","preview","compact"):""}</div>
      ${fault?`<p class="info unavailable" role="status">${repair}</p>`:""}
      ${changes.length?`<p class="info">待验证 v${row.staged} 改动了${changes.join("、")}。切换后将结束本角色的旧会话。</p>`:""}
      <div class="table-box"><table aria-label="本地版本">
        <thead><tr><th>版本</th><th>标记</th><th>模型回放</th><th>形象与音色</th><th>问答 / 工具</th><th>摘要</th><th>操作</th></tr></thead>
        <tbody>${data.versions.map(x=>x.unavailable?
        `<tr><td><strong>v${safe(x.version)}</strong></td><td><span class="tag unavailable">校验失败</span></td>
        <td colspan="5">配置不可用</td></tr>`:
        `<tr><td><strong>v${x.version}</strong></td>
        <td><span class="tag ${x.version===row.current?"ok":""}">${status(x.version)}</span></td>
        <td>${models[x.model]}</td><td>${looks[x.look]} · ${voices[x.voice]}</td>
        <td>${x.articles} / ${x.tools}</td><td class="mono">${x.digest}</td><td>${target(x.version)}</td></tr>`).join("")}</tbody>
      </table></div>
      <small>显示最近 32 个本地版本和可切换目标。回滚只恢复当前角色的配置与资料库，会保留已交付的访客记忆。</small>
    </div>
    <div class="card block">
      <div class="split"><h2>${icon("clock")}操作日志</h2>
        <select aria-label="筛选日志" id="filter">${options({all:"全部操作",ask:"提问",delivery:"交付",session:"会话",version:"版本"},"all")}</select></div>
      <div class="stats">
        <div><b>${data.events.length}</b>最近事件</div>
        <div><b>${queryEvents.length}</b>提问次数</div>
        <div><b>${queryEvents.length?Math.max(...queryEvents.map(x=>x.elapsed_ms)).toFixed(1):"—"} <em>ms</em></b>最长本地问答</div>
      </div>
      <div class="table-box log"><table aria-label="操作日志">
        <thead><tr><th>本机时间</th><th>版本</th><th>操作</th><th>会话</th><th>结果</th><th>本机耗时</th></tr></thead>
        <tbody id="entries"></tbody>
      </table></div>
      <small>仅显示最近 80 个事件。日志不含问答正文或访客身份。问答耗时不含外部模型、音频和网络时延。</small>
    </div>`;
  if(row.spec||row.running)bindToggle(row);
  if(row.spec) {
    q("#edit").onclick=()=>go("config");
    q("#preview").onclick=()=>go("preview");
  }
  function labelCells() {
    for(const table of qa(".table-box table")) {
      const headings=qa("th",table).map(th=>th.textContent);
      qa("tbody tr",table).forEach(tr=>qa("td",tr).forEach((cell,i)=>{
        if(cell.colSpan===1)cell.dataset.label=headings[i];
      }));
    }
  }
  function filter() {
    const category=q("#filter").value;
    const rows=data.events.filter(e=>{
      const type=["connect","disconnect"].includes(e.operation)?"session":
        ["ask","delivery"].includes(e.operation)?e.operation:"version";
      return category==="all"||category===type;
    });
    q("#entries").innerHTML=rows.map(e=>`<tr>
      <td class="mono">${safe(dateTime(e.utc))}</td><td>v${e.version}</td><td>${events[e.operation]||"其他"}</td>
      <td class="mono">${safe(e.session)||"—"}</td><td>${results[e.status]||"记录"}</td>
      <td class="mono">${e.operation==="ask"?e.elapsed_ms.toFixed(2)+" ms":"—"}</td></tr>`).join("")||
      '<tr><td colspan="6" class="none">暂无匹配记录</td></tr>';
    labelCells();
  }
  q("#filter").onchange=filter;
  filter();
  for(const type of ["activate","rollback"]) {
    const btn=q("#"+type);
    if(!btn)continue;
    btn.onclick=locked(async()=>{
      const n=type==="activate"?row.staged:row.previous;
      const title=type==="activate"?"切换至":"回滚到";
      if(!await confirmWith(title+" v"+n+"？","仅作用于「"+roleName(row)+"」。旧会话将关闭，访客记忆会保留。本机以外的服务不受影响。",title+" v"+n))return;
      announce(await api(type,{role:row.role,revision:row.revision}));
      await render();
      notify("已"+title+" v"+n);
    });
  }
}
function gates() {
  const state={blocked:"未通过",pending:"待验收",locked:"未开放"};
  content.innerHTML=`
    <div class="heading"><div><h1>验收演练</h1><p>在临时目录从头验证两个虚构角色，工作区资料和版本保持不变。</p></div>
      ${iconBtn("run","运行离线演练","play","primary")}</div>
    <div class="card block">
      <h2>${icon("gates")}分步迁移与回退</h2><div id="result" role="status"></div>
    </div>
    <div class="card block"><div class="split"><h2>${icon("lock")}真实环境关卡</h2><span class="tag">只读快照</span></div>
      <p class="info">截至 2026 年 12 月 25 日的开发记录。工作台只处理虚构角色，演练结果不会改变下列状态。</p>
      <div id="gates">${snapshot.gates.map(x=>`<div class="gate">
        <strong>${safe(x.label)}</strong><span>${safe(x.note)}</span>
        <b class="tag ${x.status}">${state[x.status]}</b></div>`).join("")}</div>
    </div>`;
  const button=q("#run"), result=q("#result");
  const steps={appearance:"形象与声音",dialogue:"对话与记忆",knowledge:"独立知识库",guide:"展厅导览",consult:"业务咨询",fay:"Fay 模拟"};
  function show(report) {
    result.innerHTML=`<p>${report?"已完成 "+report.steps.length+" 步。故障回退"+(report.fault_rollback?"成功":"失败")+"，剩余会话 "+report.remaining+" 个。":"从空库到独立查阅、导览和业务咨询，并注入一次缺失资料的版本验证回滚。"}</p>
      <div class="steps">${Object.entries(steps).map(([key,name],i)=>`
        <div class="step ${report?"done":""}"><span>${report?icon("check"):"0"+(i+1)}</span>${name}
          <small>${report?report.steps[i].switch_ms.toFixed(1)+" ms":"待演练"}</small></div>`).join("")}</div>
      <small>耗时包含本地小样本建库、验证和版本切换。音视频与真实网络性能需单独测试。</small>`;
    if(report)button.innerHTML=icon("reload")+"重新演练";
  }
  show(replayResult);
  button.onclick=locked(async()=>{
    button.disabled=true;
    result.textContent="正在建立临时资料库，交替检查两个角色和三种访问权限…";
    try {
      replayResult=await api("rehearse");
      show(replayResult);
    } catch(e) {
      result.textContent="本次演练未完成，临时资源已停止。";
      throw e;
    } finally {button.disabled=false;}
  });
}
render().catch(err=>{
  content.innerHTML=`<div class="ended"><h1>未能打开本机工作台</h1><p>${safe(err.message)}</p></div>`;
});
})();
