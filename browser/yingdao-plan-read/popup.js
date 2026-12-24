const el = id => document.getElementById(id);
el("version").textContent = "哨兵 " + chrome.runtime.getManifest().version;
let working = false;
async function send(type) {
  if (working) return;
  working=true;
  if (type !== "status") el("state").textContent="正在处理…";
  for (const button of document.querySelectorAll("button,input")) button.disabled = true;
  try {
    const response = await chrome.runtime.sendMessage({type,automatic:el("automatic").checked,patrol:el("patrol").checked,login:el("login").checked});
    if (response.automatic != null) {
      el("automatic").checked = response.automatic;
      el("login").checked = response.login;
      el("patrol").checked = response.patrol === true;
      el("time").textContent = response.verified ? "上次读取成功  " + new Date(response.verified).toLocaleString("zh-CN") : "尚未验证";
    }
    el("state").textContent = response.note || (response.automatic ? "已开启 · 等待哨兵读取" : "尚未开启自动连接");
  } catch {
    el("state").textContent="插件暂未响应，请重新打开";
  } finally {
    working=false;
    for (const button of document.querySelectorAll("button,input")) button.disabled = false;
    el("login").disabled = el("patrol").disabled = !el("automatic").checked;
  }
}
for (const key of ["automatic","login","patrol"]) el(key).onchange = () => send("configure");
for (const key of ["manual","test"]) el(key).onclick = () => send(key);
chrome.storage.onChanged.addListener((changes,area) => {
  if (area === "session" && (changes.note || changes.verified) && !working) send("status");
});
send("status");
