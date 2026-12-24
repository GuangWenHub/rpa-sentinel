// Synthetic isolated-world and popup tests. Never contact the browser or Yingdao.
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");
const {webcrypto} = require("node:crypto");
const load = file => fs.readFileSync(path.join(__dirname,"../browser/yingdao-plan-read",file),"utf8");
const origin = "https://console.yingdao.com";
const id = "00000000-0000-0000-0000-000000000001";
const prefix = "/api/dispatch/";
const list = {path:prefix+"v2/schedule/list",payload:{enabled:true,page:1,size:1}};
let grant="synthetic-a", requests=0, clicked=0, output, manual=false, filled=true, success=true;
const page = {top:null};
page.top = page;
const user = {getClientRects:()=>[1], matches:()=>filled};
const button = {innerText:"登 录", getClientRects:()=>[1], hasAttribute:()=>false,click:()=>clicked++};
const form = {method:"post",action:origin+"/login",innerText:"登录",
  querySelectorAll:sel => sel==="button"?[button]:sel.includes("checkbox")?[]:[user]};
const password = {...user,form};
Object.defineProperty(password,"value",{get(){throw Error("No password access");}});
const listener = {addListener(){}};
const env = vm.createContext({
  window:page,location:{origin,href:origin+"/login"}, URL,TextEncoder,crypto:webcrypto, AbortSignal,
  setTimeout,clearTimeout,getComputedStyle:()=>({visibility:"visible"}),addEventListener(){},
  chrome:{alarms:{onAlarm:listener},runtime:{onStartup:listener,onInstalled:listener,onMessage:listener}},
  document:{querySelectorAll:()=>[password],querySelector:()=>manual},
  localStorage:{getItem:()=>grant},
  fetch:async(url,options)=>{
    requests++;
    assert.equal(url.origin,"https://api.yingdao.com");
    assert.equal(options.redirect,"error");
    return {status:200,json:async()=>({success,code:200,data:output,page:{total:1}})};
  }
});
vm.runInContext(load("reader.js")+"\n"+load("manager.js"),env);

(async()=>{
  const read=env.consoleRead;
  output=[{name:"合成任务",uuid:id,secret:"do-not-export"}];
  for(const bad of [{path:prefix+"v2/schedule/update/multi/robot/schedule"},
      {...list,payload:{...list.payload,size:500}}, {path:prefix+"v2/schedule/detail",query:{scheduleUuid:"../"}}]){
    assert.equal((await read(bad)).code,"invalid");
  }
  assert.equal(requests,0);
  success=false;
  assert.equal((await read(list)).code,"invalid");
  success=true;
  const first=await read(list);
  assert.equal(first.code,"200");
  assert(!JSON.stringify(first).includes("do-not-export"));
  assert(!JSON.stringify(first).includes(grant));
  assert.equal((await read(list)).context,first.context);
  grant="synthetic-b";
  assert.notEqual((await read(list)).context,first.context);
  grant="";
  assert.equal((await read(list)).code,"401");
  grant="synthetic-c";
  const patrolRead={channel:"patrol",path:prefix+"v2/scene/inst/job/routine/view",payload:{
    page:1,size:100,createTimeBegin:"2026-01-01 00:00:00",createTimeEnd:"2026-01-01 01:00:00"}};
  for (const [text, expected] of [
    ['【'+id+'】校验失败，行号 7','校验失败，行号 7'],
    ['\n ['+id+']\r\n  数据异常\npassword=hidden','数据异常'],
    ['【'+id.slice(0,-1)+'2】其他执行',undefined],
    ['【'+id+'】token=hidden',undefined],
    ['【'+id+'】打开 https://example.invalid/hidden',undefined],
    ['【'+id+'】'+('a'.repeat(32)),undefined],
    ['【'+id+'】读取 C:\\hidden',undefined],
    ['【'+id+'】',undefined],
    ['【'+id+'】'+'错'.repeat(500),'错'.repeat(350)],
  ]) {
    output=[{jobUuid:id, jobRemark:text, robotParams:"hidden",screenshotUrl:"hidden",jobStatus:"error"}];
    const projected=await read(patrolRead);
    assert.equal(projected.data[0].remark,expected);
    assert(!JSON.stringify(projected).includes("hidden"));
  }
  output=[{jobUuid:id,jobRemark:" ",remark:"【"+id+"】备用文本"}];
  assert.equal((await read(patrolRead)).data[0].remark,"备用文本");
  assert(!JSON.stringify(await read({...patrolRead,channel:"plans"})).includes("备用文本"));
  assert.equal((await read({...list,channel:"patrol"})).code,"invalid");
  output={sceneInstUuid:id,children:[{jobUuid:"j",remark:"重试-运行结束",log:"do-not-export"}]};
  const probe={path:prefix+"v3/scene/inst/process/detail",query:{sceneInstUuid:id}};
  const detail=(await read(probe)).data;
  assert(!("remark" in detail));
  assert.equal(detail.jobs[0].remark,"重试");
  assert(!JSON.stringify(detail).includes("do-not-export"));
  output={instUuid:id,followSceneInstUuid:"other"};
  assert.equal((await read({path:prefix+"v5/inst/query/process/detail",query:{instUuid:id}})).data.remark,"重试");
  for (const [autofill,challenge,expected] of [[false,false,"manual"],[true,true,"manual"],[true,false,"clicked"]]) {
    filled=autofill;
    manual=challenge;
    assert.equal(env.loginForm(true),expected);
  }
  assert.equal(clicked,1);
  form.method="get";
  assert.equal(env.loginForm(true),"manual");
  form.method="post";
  env.location.origin="https://not-yingdao.invalid";
  assert.equal(env.loginForm(true),"manual");
  assert.equal(clicked,1);
  env.location.origin=origin;
  const local={automatic:true,login:true};
  env.chrome.storage={local:{get:async()=>local,set:async row=>Object.assign(local,row)}};
  env.onConsole=async(id,fn,...args)=>fn(...args);
  await env.tryLogin(1,async()=>false);
  assert.equal(clicked,1);
  await env.tryLogin(1,async()=>true);
  await env.tryLogin(1,async()=>true);
  assert.equal(clicked,2);
  env.indicate=async()=>{};
  env.consoleTab=async recovering=>recovering?2:1;
  env.sleep=async()=>{};
  env.chrome.tabs={get:async()=>({status:"complete"})};
  env.chrome.storage.session={set:async()=>{}};
  env.onConsole=async(id,fn)=>fn===env.loginForm?"wait":id===1?{code:"401"}:{code:"200",success:true};
  assert.equal((await env.perform(list,async()=>true)).success,true);
  assert.equal((await env.perform(list,async()=>false)).code,"paused");
  output=JSON.parse(fs.readFileSync(0,"utf8"));
  const projection=await read({path:prefix+"v2/schedule/detail",query:{scheduleUuid:id}});
  assert.equal(projection.code,"200");
  assert(!JSON.stringify(projection).includes("preserve"));
  process.stdout.write(JSON.stringify(projection.data));
})().catch(err=>{console.error(err);process.exitCode=1;});
