// Runs in an isolated world on the console origin. Only return field projections.
async function consoleRead(task) {
  if (location.origin !== "https://console.yingdao.com" || window !== window.top) return {code: "missing"};
  const {path, payload, query} = task;
  const list = "/api/dispatch/v2/schedule/list";
  const detail = "/api/dispatch/v2/schedule/detail";
  const history = "/api/dispatch/v3/scene/inst/page";
  const jobs = "/api/dispatch/v2/scene/inst/job/routine/view";
  const patrol = task.channel === "patrol";
  if (patrol && ![history, jobs].includes(path)) return {code:"invalid"};
  const keys = new Map([[detail, "scheduleUuid"], ["/api/dispatch/v3/scene/inst/process/detail", "sceneInstUuid"],
    ["/api/dispatch/v5/inst/query/process/detail", "instUuid"]]);
  const uuid = x => typeof x === "string" && /^[0-9a-f-]{36}$/i.test(x);
  const date = x => typeof x === "string" && /^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$/.test(x);
  const invalid = {code: "invalid"};
  const url = new URL("https://api.yingdao.com");
  const options = {redirect:"error", cache:"no-store", signal:AbortSignal.timeout(14000)};
  if (keys.has(path)) {
    const key = keys.get(path);
    if (payload || !uuid(query?.[key]) || Object.keys(query).length !== 1) return invalid;
    url.searchParams.set(key, query[key]);
  } else {
    if (query || ![list, history, jobs].includes(path) || !Number.isInteger(payload?.page) ||
        payload.page < 1 || payload.page > 100 || ![1, 100].includes(payload.size)) return invalid;
    const body = {page:payload.page, size:payload.size};
    if (path === list) {
      if (typeof payload.enabled !== "boolean") return invalid;
      body.enabled = payload.enabled;
    } else {
      const {createTimeBegin, createTimeEnd, scheduleUuidList} = payload;
      if (!date(createTimeBegin) || !date(createTimeEnd) || createTimeBegin > createTimeEnd) return invalid;
      Object.assign(body, {createTimeBegin, createTimeEnd});
      if (path === history) {
        if (payload.isLast !== false) return invalid;
        body.isLast = false;
        if (scheduleUuidList) {
          if (!Array.isArray(scheduleUuidList) || !scheduleUuidList.every(uuid)) return invalid;
          body.scheduleUuidList = scheduleUuidList;
        }
      }
    }
    options.method = "POST";
    options.body = JSON.stringify(body);
  }
  url.pathname = path;
  if (!globalThis.sentinelDocument) {
    globalThis.sentinelDocument = crypto.randomUUID();
    addEventListener("storage", e => {
      if (!e.key || e.key === "ACCESS_TOKEN") globalThis.sentinelDocument = crypto.randomUUID();
    });
  }
  let response, body, context;
  try {
    // Same first-party request as the manual reader. The grant stays in this tab.
    const grant = localStorage.getItem("ACCESS_TOKEN");
    if (!grant) return {code:"401"};
    // Same-document storage writes do not dispatch a storage event. Keep the
    // comparison strictly inside this isolated document, never in extension storage.
    const stamp = new Uint8Array(await crypto.subtle.digest("SHA-256",new TextEncoder().encode(grant)));
    if (globalThis.sentinelStamp && stamp.some((x,i) => x !== globalThis.sentinelStamp[i])) {
      globalThis.sentinelDocument = crypto.randomUUID();
    }
    globalThis.sentinelStamp = stamp;
    context = globalThis.sentinelDocument;
    response = await fetch(url, {...options, headers:{
      Authorization: "Bearer " + grant, "Content-Type":"application/json", timezone:"%2B08%3A00",
    }});
    if (response.status !== 200) {
      const after = response.headers.get("Retry-After");
      return {code:String(response.status), retryAfter:/^\d{1,5}$/.test(after) ? after : null};
    }
    body = await response.json();
    if (context !== globalThis.sentinelDocument || grant !== localStorage.getItem("ACCESS_TOKEN")) {
      globalThis.sentinelDocument = crypto.randomUUID();
      return {code:"401"};
    }
  } catch {
    return {code:"network"};
  }
  if (body?.success !== true || !["200", "0"].includes(String(body.code))) {
    return {code:/^-?\d{1,12}$/.test(body?.code) && !["0","200"].includes(String(body.code)) ? String(body.code) : "invalid"};
  }
  const pick = (obj, fields) => Object.fromEntries(fields.split(" ").filter(k =>
    Object.hasOwn(obj, k) && (obj[k] === null || ["string","number","boolean"].includes(typeof obj[k])))
    .map(k => [k,obj[k]]));
  function evidence(row, fields) {
    const slim = pick(row, fields);
    const present = x => typeof x === "string" ? !["","null","[]","{}"].includes(x.trim().toLowerCase())
      : x && (typeof x !== "object" || Object.keys(x).length > 0);
    if (present(row.retryList) || present(row.followSceneInstUuid) ||
        /重试|重新运行|重新执行|\bretr(?:y|ied|ies)\b/i.test(row.remark || "")) slim.remark = "重试";
    else if (Object.hasOwn(row, "remark")) slim.remark = "";
    return slim;
  }
  function timeout(src, prefix, dest) {
    const k = prefix + "Settings";
    if (!Object.hasOwn(src, k)) return;
    const settings = src[k];
    if (settings === null) { dest[k] = null; return; }
    const allowed = ["","Day","Hour","Min"].map(s => prefix+s);
    if (typeof settings !== "object" || Array.isArray(settings) ||
        Object.keys(settings).some(key => !allowed.includes(key) ||
        !(settings[key] === null || Number.isSafeInteger(settings[key])))) {
      dest[k] = false; // Keep unverified values invalid in read_value.
    } else dest[k] = settings;
  }
  async function hash(obj, spaced=false) {
    const comma = spaced ? ", " : ",";
    const colon = spaced ? ": " : ":";
    function json(x) {
      if (Array.isArray(x)) return "[" + x.map(json).join(comma) + "]";
      if (x && typeof x === "object") return "{" + Object.keys(x).sort().map(k =>
        JSON.stringify(k) + colon + json(x[k])).join(comma) + "}";
      if (typeof x === "number" && !Number.isSafeInteger(x)) throw Error("precision");
      return JSON.stringify(x ?? null);
    }
    const digest = await crypto.subtle.digest("SHA-256",new TextEncoder().encode(json(obj)));
    return [...new Uint8Array(digest)].map(n => n.toString(16).padStart(2,"0")).join("");
  }
  const result = {code:"200", success:true, context};
  const data = body.data;
  try {
    if (path === detail) {
      const plan = pick(data, "name uuid scheduleUuid enabled createTime updateTime executeScope enabledWaitTimeout");
      timeout(data, "waitTimeout", plan);
      plan.robots = data.robots.map(row => {
        const robot = pick(row,"robotUuid slotUuid uuid robotName name enableRunTimeout");
        timeout(row, "runTimeout", robot);
        return robot;
      });
      const critical = Object.fromEntries(["type","clientScope","robotClientUuids","robotClientGroup","executeScope"]
        .filter(k => Object.hasOwn(data,k)).map(k => [k, data[k]]));
      critical.robots = data.robots.map(row => Object.fromEntries(Object.entries(row)
        .filter(([k]) => !["enableRunTimeout","runTimeoutSettings","name","robotName","remark"].includes(k))));
      plan.criticalHash = await hash(critical);
      plan.benignHash = await hash([data.name, data.remark, data.enabledWaitTimeout, data.waitTimeoutSettings,
        ...data.robots.map(r=>[r.enableRunTimeout, r.runTimeoutSettings])],true);
      result.data = plan;
    } else if (keys.has(path)) {
      if (!data || !Object.keys(data).length) return {...result,data:null};
      const slim = evidence(data, "sceneInstUuid instUuid taskUuid uuid scheduleUuid status hasJob");
      const children = new Set("result records children jobs jobList taskClients subTasks taskClientList runRecords processList processes recordList jobRecords taskJobs taskExecutions executions apps data".split(" "));
      const pending = [data], seen = new Map();
      slim.jobs = [];
      while (pending.length) {
        const row = pending.pop();
        if (Array.isArray(row)) pending.push(...row);
        else if (row && typeof row === "object") {
          if (typeof row.jobUuid === "string") {
            if (seen.has(row.jobUuid) && seen.get(row.jobUuid) !== JSON.stringify(row)) return invalid;
            seen.set(row.jobUuid,JSON.stringify(row));
            slim.jobs.push(evidence(row,"jobUuid robotUuid slotUuid status jobStatus"));
          }
          for (const k of children) if (Object.hasOwn(row,k)) pending.push(row[k]);
        }
      }
      result.data = slim;
    } else {
      result.page = {total:body.page?.total};
      if (!Array.isArray(data) || data.length > payload.size || !Number.isSafeInteger(result.page.total)) return invalid;
      if (patrol) {
        // Keep the signed patrol projection independent from plan evidence.
        // Omit input parameters, links, full logs, screenshots and retry chains.
        result.data = data.map(row => {
          if (path === history) return pick(row, "uuid sceneName taskName scheduleUuid createTime sourceType");
          const run = pick(row, "jobUuid sceneInstUuid robotUuid robotName robotClientUuid robotClientName jobStatus status startTime endTime createTime triggerTime taskName sceneName scheduleUuid");
          // Only strip a leading execution ID when it belongs to this exact row.
          // Scan the remaining first line before truncating or returning anything.
          const raw = [row.jobRemark, row.remark, row.errorMessage, row.errorMsg]
            .find(value => typeof value === "string" && value.trim());
          if (raw) {
            let text = raw.slice(0,2048).trimStart();
            const marker = /^(?:【([a-f0-9-]{36})】|\[([a-f0-9-]{36})\])/i.exec(text);
            if (marker) {
              const id = marker[1] || marker[2];
              if (!/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(id) ||
                  id.toLowerCase() !== String(row.jobUuid).toLowerCase()) return run;
              text = text.slice(marker[0].length).trimStart();
            }
            const summary = text.split(/[\r\n\u2028\u2029]/,1)[0].trim();
            if (summary && !/(?:authorization|cookie|password|passwd|secret|token|api[ _-]?key|access[ _-]?key|口令|密码|密钥|令牌|(?:Bearer|Basic)\s|https?:|:\/\/|[a-z]:\\|\\\\|[a-z0-9_+/=-]{24,})/i.test(summary)) {
              run.remark = summary.slice(0,350);
            }
          }
          return run;
        });
        return result;
      }
      result.data = data.map(row => path === list ? pick(row,"uuid name") : evidence(row,
        path === history ? "uuid sceneName taskName sourceType sourceUuid scheduleUuid status createTime updateTime executeScope"
          : "jobUuid sceneInstUuid robotUuid slotUuid jobStatus startTime endTime"));
    }
    return result;
  } catch {
    return invalid;
  }
}
