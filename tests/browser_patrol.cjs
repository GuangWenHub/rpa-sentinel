// The VM has a fake console world and mock extension APIs. Nothing is sent to a browser.
const assert = require("node:assert/strict");
const fs = require("node:fs"), path = require("node:path"), vm = require("node:vm");
const {webcrypto} = require("node:crypto");
const load = file => fs.readFileSync(path.join(__dirname,"../browser/yingdao-plan-read",file),"utf8");
const window = {};
window.top = window;
const listener = {addListener(){}};
const origin = "https://console.yingdao.com";
const manifest = JSON.parse(load("manifest.json"));
let network = 0, patrol = false, task = "sentinel.version", reply;
const body = [{
  jobUuid:"job",sceneInstUuid:"scene",robotName:"应用",robotClientName:"bot1",jobStatus:"error",
  remark:"找不到元素\nsecret=private-data",screenshotUrl:"private-data",robotParams:"private-data",
  retryList:[{jobUuid:"private-data"}],
}];
const env = vm.createContext({
  crypto:webcrypto, TextEncoder, URL, AbortSignal, location:{origin}, window,
  chrome:{alarms:{onAlarm:listener},runtime:{getManifest:()=>manifest,onStartup:listener,onInstalled:listener,onMessage:listener},
    storage:{local:{get:async()=>({automatic:true,patrol})}}},
  localStorage:{getItem:()=>"temporary-fake"}, addEventListener(){}, setTimeout(){}, clearTimeout(){},
  fetch:async(url,params)=>{
    assert.equal(url.origin, "https://api.yingdao.com");
    assert.equal(params.redirect,"error");
    network++;
    return {status:200,json:async()=>({success:true,code:200,data:body,page:{total:1}})};
  }
});
vm.runInContext(load("reader.js")+"\n"+load("manager.js"),env);
(async()=>{
  env.signedJob = async probe => {
    assert.equal(probe, true);
    return {id:"run", owner:"test", channel:"patrol",path:task};
  };
  env.bridge = async (p,data,probe)=>{
    assert.equal(probe,true);
    if (p === "/read-result") reply = data.result;
    return {ok:true};
  };
  env.showResult = async()=>{};
  await env.patrolPump();
  assert.equal(reply.version,manifest.version);
  assert.equal(reply.patrol,false);
  assert.equal(network,0);
  task = "/api/dispatch/v2/scene/inst/job/routine/view";
  await env.patrolPump();
  assert.equal(reply.code,"paused");
  assert.equal(network,0);
  const req={channel:"patrol",path:task,payload:{page:1,size:100,createTimeBegin:"2026-01-01 12:00:00",createTimeEnd:"2026-01-01 13:00:00"}};
  for(const url of ["/api/dispatch/v2/schedule/list","/api/dispatch/v2/schedule/update/multi/robot/schedule"]){
    assert.equal((await env.consoleRead({...req,path:url})).code,"invalid");
  }
  assert.equal(network,0);
  patrol=true;
  const result=await env.consoleRead(req);
  assert.equal(result.data[0].remark,"找不到元素");
  assert.equal(result.data[0].robotClientName,"bot1");
  assert(!JSON.stringify(result).includes("private-data"));
  assert(!JSON.stringify(result).includes("temporary-fake"));
  body[0].remark="Bearer private-data";
  assert(!JSON.stringify(await env.consoleRead(req)).includes("private-data"));
  const planEvidence=await env.consoleRead({...req,channel:"plans"});
  assert.equal(planEvidence.data[0].remark,"重试");
  assert(!JSON.stringify(planEvidence).includes("bot1"));
  assert(!JSON.stringify(planEvidence).includes("private-data"));
  console.log("PASS");
})().catch(e=>{console.error(e);process.exitCode=1;});
