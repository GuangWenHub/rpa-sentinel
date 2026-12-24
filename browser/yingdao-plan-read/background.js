importScripts("reader.js", "manager.js");
const consoleOrigin = "https://console.yingdao.com";
const bridgeOrigin = "http://127.0.0.1:38439";

async function readPlan(id, name, cacheSession, authOnly, renewing = false) {
  if (location.origin !== "https://console.yingdao.com") return { error: "login" };
  const token = localStorage.getItem("ACCESS_TOKEN");
  if (!token) return { error: "login" };
  if (renewing) return { session: { token, expiresAt: null } };
  const headers = { Authorization: "Bearer " + token, "Content-Type": "application/json" };
  async function sessionInfo() {
    let expiresAt = null;
    try {
      const check = new URL("https://api.yingdao.com/oauth/check_token");
      check.searchParams.set("token", token);
      const response = await fetch(check, {
        headers, redirect: "error", cache: "no-store", signal: AbortSignal.timeout(4000),
      });
      const payload = await response.json();
      if (response.ok && String(payload.code) === "200") {
        const metadata = payload.data || payload;
        const now = Math.floor(Date.now() / 1000);
        const absolute = Number(metadata.exp);
        const remaining = Number(metadata.expires_in ?? metadata.expiresIn);
        if (absolute > now && Number.isSafeInteger(absolute)) expiresAt = absolute;
        else if (remaining > 0 && Number.isSafeInteger(remaining)) expiresAt = now + remaining;
      }
    } catch {
      // The desktop verifies the credential with the subsequent plan request.
    }
    return { token, expiresAt };
  }
  if (authOnly && cacheSession) return { session: await sessionInfo() };
  const validId = value => typeof value === "string" && /^[0-9a-fA-F-]{36}$/.test(value);
  if (!id) {
    const matches = new Set();
    const size = 100;
    for (const enabled of [true, false]) {
      let count = 0;
      let total = null;
      const seen = new Set();
      for (let page = 1; page <= 30; page++) {
        const response = await fetch("https://api.yingdao.com/api/dispatch/v2/schedule/list", {
          method: "POST", headers, redirect: "error", signal: AbortSignal.timeout(10000),
          body: JSON.stringify({ page, size, enabled }),
        });
        const body = await response.json();
        if (response.status === 401 || String(body.code) === "401") return { error: "login" };
        const pageTotal = body.page?.total;
        if (!response.ok || body.success !== true || !["200", "0"].includes(String(body.code))
            || !Array.isArray(body.data) || !Number.isSafeInteger(pageTotal)
            || pageTotal < 0 || (total !== null && pageTotal !== total)) return { error: "list" };
        total = pageTotal;
        for (const row of body.data) {
          if (!validId(row?.uuid) || seen.has(row.uuid)) return { error: "list" };
          seen.add(row.uuid);
          if (row.name === name) matches.add(row.uuid);
        }
        if (matches.size > 1) return { error: "ambiguous" };
        count += body.data.length;
        if (count === total) break;
        if (count > total || !body.data.length || page === 30) return { error: "list" };
      }
    }
    if (matches.size === 0) return { error: "missing" };
    [id] = matches;
  }
  const url = new URL("https://api.yingdao.com/api/dispatch/v2/schedule/detail");
  url.searchParams.set("scheduleUuid", id);
  const response = await fetch(url, {
    headers,
    redirect: "error",
    signal: AbortSignal.timeout(15000),
  });
  if (response.status === 401) return { error: "login" };
  const body = await response.json();
  if (String(body.code) === "401") return { error: "login" };
  const plan = body.data;
  const ids = [plan?.uuid, plan?.scheduleUuid].filter(Boolean);
  if (!response.ok || body.success !== true || !["200", "0"].includes(String(body.code))
      || !ids.length || ids.some(value => String(value) !== id) || !Array.isArray(plan?.robots)) {
    return { error: "detail" };
  }
  function duration(enabled, settings, prefix) {
    if (enabled === false) return "未启用";
    if (enabled !== true || !settings) return "未返回配置";
    const parts = ["Day", "Hour", "Min"].map(unit => Number(settings[prefix + unit] ?? 0));
    const total = parts[0] * 1440 + parts[1] * 60 + parts[2];
    return Number.isFinite(total) && total > 0 ? total + " 分钟" : "未返回有效时长";
  }
  const result = {
    id,
    name: String(plan.name || "").slice(0, 200),
    wait: duration(plan.enabledWaitTimeout, plan.waitTimeoutSettings, "waitTimeout"),
    apps: plan.robots.slice(0, 100).map(app => ({
      name: String(app.robotName || app.name || "未命名应用").slice(0, 200),
      runtime: duration(app.enableRunTimeout, app.runTimeoutSettings, "runTimeout"),
    })),
  };
  if (cacheSession) result.session = await sessionInfo();
  return result;
}

async function bridge(path, data = {}, patrol = false) {
  const origin = patrol ? "http://127.0.0.1:38440" : bridgeOrigin;
  const response = await fetch(origin + path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
    redirect: "error",
    signal: AbortSignal.timeout(4000),
  });
  if (!response.ok) {
    const error = new Error("bridge");
    error.status = response.status;
    throw error;
  }
  return response.json();
}

async function fingerprint(token) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(token));
  return Array.from(new Uint8Array(digest)).join("-");
}

// Only a click can start this pairing. The loop checks local state, and touches
// the original console tab's authorization only on a desktop read challenge.
async function watchRead(tabId, watch, proof, initialDigest) {
  const sent = new Set([initialDigest]);
  const pairing = { tabId, watch };
  let misses = 0;
  while (true) {
    await new Promise(resolve => setTimeout(resolve, 4000));
    const current = await chrome.tabs.get(tabId);
    if (!current.url || new URL(current.url).origin !== consoleOrigin) return;
    let execution;
    let status;
    try {
      status = await bridge("/watch", pairing);
      if (status.proof !== proof) return;
      if (!status.request) {
        misses = 0;
        continue;
      }
      [execution] = await chrome.scripting.executeScript({
        target: { tabId }, func: readPlan, args: [null, "", true, true, true],
      });
      misses = 0;
    } catch (error) {
      // Reloading the same tab can briefly interrupt script injection.
      if (error.status || ++misses >= 3) return;
      continue;
    }
    const session = execution?.result?.session;
    if (!session?.token) continue;
    const digest = await fingerprint(session.token);
    if (sent.has(digest)) continue;
    // A stop, a completed round or a new process may have intervened.
    const pending = await bridge("/watch", pairing);
    if (pending.proof !== proof || pending.request !== status.request) return;
    await bridge("/renew", { ...pairing, nonce: pending.request, result: { session } });
    sent.add(digest);
  }
}

async function manualConnect(tab) {
  const badge = (text, title) => Promise.all([
    chrome.action.setBadgeText({ tabId: tab.id, text }),
    chrome.action.setTitle({ tabId: tab.id, title }),
  ]);
  if (!tab.url || new URL(tab.url).origin !== consoleOrigin) {
    await badge("!", "请切到已登录的影刀控制台页面");
    return;
  }
  try {
    const { id, name, nonce, cacheSession, authOnly, allowReadRenewal } = await bridge("/plan");
    if (!(authOnly === true && cacheSession === true ||
        (id ? /^[0-9a-fA-F-]{36}$/.test(id) : typeof name === "string" && name.trim()))
        || typeof nonce !== "string") throw new Error("request");
    let result;
    try {
      const [execution] = await chrome.scripting.executeScript({
        target: { tabId: tab.id }, func: readPlan,
        args: [id, name, cacheSession === true, authOnly === true],
      });
      result = execution?.result || { error: "network" };
    } catch {
      result = { error: "network" };
    }
    const pair = allowReadRenewal === true && authOnly === true && !!result.session?.token;
    const response = await bridge("/result", {
      id, nonce, tabId: pair ? tab.id : null,
      result: { ...result, extensionVersion: chrome.runtime.getManifest().version },
    });
    if (pair && response.watch) {
      const digest = await fingerprint(result.session.token);
      // A closed tab, stopped desktop or finished read closes this channel.
      watchRead(tab.id, response.watch, nonce, digest).catch(() => {});
    }
    await badge(result.error ? "!" : "OK", result.error ? "请查看哨兵里的查询提示" : "授权已交给哨兵，读取状态请看哨兵");
  } catch {
    await badge("!", "请先在哨兵「计划超时建议」中点击手动连接，再点扩展");
  }
}
