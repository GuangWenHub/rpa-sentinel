const home = "https://console.yingdao.com/home";
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const decode = value => Uint8Array.from(atob(value), c => c.charCodeAt(0));
let busy = false, loginPending = false, timer;
const preferences = () => chrome.storage.local.get({automatic:false, login:false, patrol:false});

async function indicate(note, badge="") {
  const state = await chrome.storage.session.get("note");
  if (state.note === note) return;
  await chrome.storage.session.set({note});
  await chrome.action.setBadgeText({text:badge});
  await chrome.action.setTitle({title:"哨兵计划查看 · " + note});
}

async function signedJob(patrol = false) {
  const challenge = crypto.randomUUID();
  const envelope = await bridge("/read-next", {challenge}, patrol);
  if (!envelope.message) return null;
  const response = await fetch(chrome.runtime.getURL("desktop.pub"), {cache:"no-store"});
  const key = await crypto.subtle.importKey("raw",decode((await response.text()).trim()),
    {name:"ECDSA",namedCurve:"P-256"},false,["verify"]);
  if (!await crypto.subtle.verify({name:"ECDSA", hash:"SHA-256"},key,decode(envelope.signature),
      new TextEncoder().encode(envelope.message))) throw Error("pair");
  const task = JSON.parse(envelope.message);
  if (task.challenge !== challenge || (task.channel || "plans") !== (patrol ? "patrol" : "plans")) throw Error("pair");
  return task;
}

// Only use the browser's visible autofill state, never inspect the input values.
function loginForm(submit) {
  if (location.origin !== "https://console.yingdao.com" || window.top !== window) return "manual";
  const visible = node => node.getClientRects().length && getComputedStyle(node).visibility === "visible";
  const passwords = [...document.querySelectorAll('input[type=password]')].filter(visible);
  if (!passwords.length) return "wait";
  if (passwords.length !== 1 || passwords[0].autocomplete === "new-password") return "manual";
  const password = passwords[0], form = password.form;
  if (!form || new URL(form.action, location.href).origin !== location.origin ||
      /重置密码|修改密码|注册账号|忘记密码页|选择企业|切换账号/.test(document.title) ||
      document.querySelector('input[autocomplete=one-time-code],iframe[src*="captcha" i]') ||
      /验证码|扫码确认|身份验证|安全校验|登录失败|密码错误|滑块|验证身份|双重认证|动态口令/.test(form.innerText)) return "manual";
  const users = [...form.querySelectorAll('input:not([type]),input[type=text],input[type=tel],input[type=email]')].filter(visible);
  const buttons = [...form.querySelectorAll("button")].filter(b =>
    visible(b) && !b.disabled && !b.hasAttribute("formaction") && b.innerText.replace(/\s/g,"") === "登录");
  if (users.length !== 1 || buttons.length !== 1 ||
      (buttons[0].type !== "button" && form.method.toLowerCase() !== "post") ||
      buttons[0].hasAttribute("formmethod") || [...form.querySelectorAll("input[type=checkbox][required]")]
      .some(x=>!x.checked) || !password.matches(":-webkit-autofill") ||
      !users[0].matches(":-webkit-autofill")) return "manual";
  if (submit) buttons[0].click();
  return submit ? "clicked" : "ready";
}

async function onConsole(id, func, ...args) {
  const tab = await chrome.tabs.get(id);
  if (!tab.url || new URL(tab.url).origin !== consoleOrigin || tab.incognito) return null;
  const [run] = await chrome.scripting.executeScript({target:{tabId:id},func,args,world:"ISOLATED"});
  return run?.result;
}

async function consoleTab(recover=false) {
  const {managed, preferred} = await chrome.storage.session.get(["managed","preferred"]);
  const tabs = (await chrome.tabs.query({url:consoleOrigin+"/*"})).filter(tab => !tab.incognito);
  const own = tabs.find(tab => tab.id === managed);
  if (!recover) {
    const found = tabs.find(tab => tab.id === preferred) || own ||
      tabs.find(tab => tab.active) || tabs.find(tab => tab.url === home) || tabs[0];
    if (found) {
      await chrome.storage.session.set({preferred:found.id});
      return found.id;
    }
  }
  // Refresh only a tab the extension opened for recovery, never a user's work page.
  if (own && own.url === home && own.status === "complete") {
    await chrome.tabs.reload(own.id);
    return own.id;
  }
  if (own) return own.id;
  if (managed != null) {
    const open = await chrome.tabs.get(managed).catch(()=>null);
    if (open) return null; // SSO, verification or user navigation, no new login tabs.
  }
  const created = await chrome.tabs.create({url:home,active:false});
  await chrome.storage.session.set({managed:created.id,preferred:created.id});
  return created.id;
}

async function tryLogin(id, active) {
  if (await onConsole(id, loginForm, false) !== "ready" || !(await preferences()).login) return;
  if (loginPending) return;
  loginPending = true;
  try {
    const {lastAttempt=0} = await chrome.storage.local.get("lastAttempt");
    if (Date.now()-lastAttempt < 15*60*1000 || !await active()) return;
    await chrome.storage.local.set({lastAttempt:Date.now()});
    if ((await preferences()).login && await active()) await onConsole(id, loginForm, true);
  } finally { loginPending = false; }
}

async function perform(task, active) {
  if (!await active()) return {code:"paused"};
  let id = await consoleTab();
  if (id == null) return {code:"manual"};
  let result = await onConsole(id,consoleRead,task).catch(()=>null);
  if (result && result.code !== "401") return result;
  if (!await active()) return {code:"paused"};
  await indicate("正在恢复影刀连接","…");
  id = await consoleTab(true);
  if (id == null) return {code:"manual"};
  for (const delay of [1200,2200,3500,4500]) {
    await sleep(delay);
    if (!await active()) return {code:"paused"};
    try {
      if ((await chrome.tabs.get(id)).status !== "complete") continue;
      const state = await onConsole(id,loginForm,false);
      if (!state || state === "manual") return {code:"manual"};
      if (state === "ready") {
        await tryLogin(id,active);
        continue;
      }
      result = await onConsole(id,consoleRead,task);
      if (result && result.code !== "401") {
        await chrome.storage.session.set({preferred:id});
        return result;
      }
    } catch { /* Navigation can invalidate the document during sign-in. */ }
  }
  return {code:"manual"};
}

const messages = {
  "200":"已连通 · 只读", "manual":"请在影刀页完成登录或验证", "network":"网络暂不可用",
  "paused":"已暂停自动连接", "429":"读取限流，等待哨兵退避", "missing":"请检查影刀标签页",
};
async function showResult(result) {
  const code = result.code === "200" && result.success !== true ? "invalid" : result.code;
  const note = messages[code] || "查询失败，请检查影刀权限和插件版本";
  await indicate(note,code === "200" ? "OK":"!");
  if (code === "200") await chrome.storage.session.set({verified:Date.now()});
  return note;
}

async function pump() {
  if (!(await preferences()).automatic || busy) return;
  busy = true;
  let delay = 7500;
  try {
    const task = await signedJob();
    if (!task) { delay=500; return; }
    const {id,owner} = task;
    const active = async () => (await preferences()).automatic && (await bridge("/read-active",{id,owner})).ok;
    const result = await perform(task,active);
    if ((await bridge("/read-active",{id,owner})).ok) {
      if (!(await preferences()).automatic) {
        await bridge("/read-result",{id,owner,result:{code:"paused"}});
        return;
      }
      await bridge("/read-result",{id,owner,result});
      await showResult(result);
    }
    delay=10;
  } catch (e) {
    if (e.message === "pair") await indicate("哨兵配对不匹配，已拒绝请求","!");
    // No local reader while idle. The alarm will also wake a suspended worker.
  } finally {
    busy = false;
    clearTimeout(timer);
    if ((await preferences()).automatic) timer=setTimeout(pump,delay);
  }
}
// Independent endpoint. No patrol read or login is started by the version probe.
let patrolBusy = false, patrolTimer;
async function patrolPump() {
  if (patrolBusy || !(await preferences()).automatic) return;
  patrolBusy = true;
  let delay = 7500;
  try {
    const task = await signedJob(true);
    if (!task) { delay = 450; return; }
    const {id,owner} = task;
    const prefs = await preferences();
    if (!prefs.automatic) return;
    const connected = async () => (await bridge("/read-active",{id,owner},true)).ok;
    const active = async () => {
      const current = await preferences();
      return current.automatic && current.patrol && await connected();
    };
    let result;
    if (task.path === "sentinel.version") {
      result = {code:"200",version:chrome.runtime.getManifest().version,patrol:prefs.patrol === true};
    } else {
      const allowed = ["/api/dispatch/v3/scene/inst/page","/api/dispatch/v2/scene/inst/job/routine/view"];
      if (!allowed.includes(task.path)) return;
      result = await perform(task,active);
      if (!await active()) result = {code:"paused"};
    }
    if (await connected()) {
      await bridge("/read-result",{id,owner,result},true);
      if (task.path !== "sentinel.version") await showResult(result);
    }
    delay = 10;
  } catch (e) {
    if (e.message === "pair") await indicate("哨兵配对不匹配，已拒绝巡检","!");
  } finally {
    patrolBusy = false;
    clearTimeout(patrolTimer);
    if ((await preferences()).automatic) patrolTimer = setTimeout(patrolPump, delay);
  }
}

async function start() {
  if ((await preferences()).automatic) {
    if (!(await chrome.storage.session.get("note")).note) await indicate("已开启 · 等待哨兵读取");
    if (!await chrome.alarms.get("read")) await chrome.alarms.create("read",{periodInMinutes:0.5});
    pump();
    patrolPump();
  } else {
    clearTimeout(patrolTimer);
    clearTimeout(timer);
    await chrome.alarms.clear("read");
    await indicate("已暂停自动连接");
  }
}
chrome.alarms.onAlarm.addListener(a => { if (a.name === "read") { pump(); patrolPump(); } });
chrome.runtime.onStartup.addListener(start);
chrome.runtime.onInstalled.addListener(start);
chrome.runtime.onMessage.addListener((msg,sender,respond)=>{
  if (sender.url !== chrome.runtime.getURL("popup.html") || sender.id !== chrome.runtime.id) return;
  (async()=>{
    if (msg.type === "configure") {
      await chrome.storage.local.set({automatic:msg.automatic === true, patrol:msg.automatic === true && msg.patrol === true, login:msg.automatic === true && msg.login === true});
      if (msg.automatic) await indicate("已开启 · 等待哨兵读取");
      await start();
    } else if (msg.type === "test") {
      const probe = {path:"/api/dispatch/v2/schedule/list",payload:{size:1,page:1,enabled:true}};
      await showResult(await perform(probe, async()=>true));
    } else if (msg.type === "manual") {
      const [tab] = await chrome.tabs.query({active:true,currentWindow:true});
      await manualConnect(tab);
      return {note:await chrome.action.getTitle({tabId:tab.id})};
    }
    return {...await preferences(),...await chrome.storage.session.get(["note","verified"])};
  })().then(respond,()=>respond({note:"未接通，请检查影刀页面和插件权限"}));
  return true;
});
