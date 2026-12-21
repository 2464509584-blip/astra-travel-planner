"use strict";

const $ = (id) => document.getElementById(id);
const apiOrigin = window.KNOWGO_API_ORIGIN || (location.protocol === "file:" ? "http://127.0.0.1:8000" : "");
const state = { token: "", user: null, conversation: null, demo: false, busy: false, activeCard: null, latestPlan: "" };
const welcome = $("chat").firstElementChild.cloneNode(true);
let registerMode = false;
let planRequest = 0;

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text != null) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function showNotice(text = "") {
  $("notice").textContent = text;
  $("notice").hidden = !text;
}

function appendChat(element) {
  $("chat").append(element);
  scrollChat();
  return element;
}

function scrollChat() {
  $("chat").scrollTop = $("chat").scrollHeight;
}

function bubble(role, text = "") {
  return appendChat(node("div", text, "bubble " + role));
}

function setPlanStatus(text = "生成后的每日安排会出现在这里。", id = "") {
  state.latestPlan = id;
  $("plan-status").textContent = text;
  $("open-plan").hidden = !id;
}

function resetChat() {
  state.conversation = null;
  state.activeCard = null;
  $("chat").replaceChildren(welcome.cloneNode(true));
  $("current-title").textContent = state.demo ? "杭州两日游 · 样例" : "旅行规划";
  $("confirm-step").hidden = true;
  showNotice();
  setPlanStatus();
}

function updateControls() {
  for (const button of document.querySelectorAll("#message-form button, #trip-form button, #new-trip, #demo-toggle, #account, #history button, #confirm-step")) {
    button.disabled = state.busy;
  }
  state.activeCard?.update();
}

async function perform(action, fallback = "操作失败，请重试。") {
  if (state.busy) return;
  state.busy = true;
  showNotice();
  updateControls();
  try {
    await action();
  } catch (error) {
    showNotice(error instanceof ApiError ? error.message : fallback);
  } finally {
    state.busy = false;
    $("progress").textContent = "";
    updateControls();
  }
}

class ApiError extends Error {}

async function request(path, { method = "GET", body, auth = true, stream = false } = {}) {
  const headers = { Accept: stream ? "text/event-stream" : "application/json" };
  if (body) headers["Content-Type"] = "application/json";
  if (auth && state.token) headers.Authorization = "Bearer " + state.token;

  let response;
  try {
    response = await fetch(apiOrigin + "/api/v1" + path, {
      method, headers, body: body ? JSON.stringify(body) : undefined
    });
  } catch {
    throw new ApiError("无法连接旅行服务，请检查服务器和网络后重试。");
  }

  if (response.ok && stream && response.headers.get("content-type")?.includes("text/event-stream")) {
    return response;
  }

  const result = await response.json().catch(() => null);
  if (response.status === 401 && auth) {
    signOut();
    throw new ApiError("登录已失效，请重新登录。");
  }
  if (response.status >= 500) throw new ApiError("旅行服务暂时出错，请稍后重试。");
  if (!response.ok || (result?.code && ![0, 200, 201].includes(result.code))) {
    const message = result?.msg || result?.detail;
    throw new ApiError(typeof message === "string" ? message : "请求失败（" + response.status + "）。");
  }
  if (stream || !result) throw new ApiError("服务返回了意外的响应，请检查 API 配置。");
  return result.data ?? result;
}

function showAuth() {
  setAuthMode(false);
  $("auth-dialog").showModal();
}

function setAuthMode(register) {
  registerMode = register;
  $("auth-heading").textContent = register ? "创建知行账号" : "登录知行";
  $("auth-submit").textContent = register ? "注册并登录" : "登录";
  $("auth-mode").textContent = register ? "使用已有账号登录" : "创建账号";
  $("email-field").hidden = !register;
  const { email, password } = $("auth-form").elements;
  email.required = register;
  password.minLength = register ? 6 : 0;
  password.autocomplete = register ? "new-password" : "current-password";
  $("auth-error").hidden = true;
}

function signOut() {
  state.token = "";
  state.user = null;
  state.demo = false;
  resetChat();
  updateAccount();
  $("history").replaceChildren(node("p", "登录后查看历史对话"));
}

function updateAccount() {
  $("account").textContent = state.user ? "退出 " + state.user : "登录 / 注册";
  $("mode-label").hidden = !state.demo;
  $("demo-toggle").textContent = state.demo ? "退出样例" : "体验样例行程";
}

async function refreshHistory() {
  if (state.demo || !state.token) return;
  const entries = await request("/conversations");
  const items = entries.map((entry) => {
    const button = node("button", entry.title || "新对话");
    button.type = "button";
    button.setAttribute("aria-current", String(entry.id === state.conversation?.id));
    button.addEventListener("click", () => perform(() => openConversation(entry)));
    return button;
  });
  $("history").replaceChildren(...(items.length ? items : [node("p", "还没有创建对话")]));
  updateControls();
}

async function openConversation(entry) {
  const data = await request("/messages?conversation_id=" + encodeURIComponent(entry.id));
  resetChat();
  setConversation(entry);
  let pendingCard;
  for (const message of data.messages || []) {
    if (!["assistant", "user"].includes(message.role)) continue;
    const extra = message.extra_info || {};
    const text = extra.original || message.content;
    if (text) addMessage(message.role, text);
    if (extra.skill_ui) {
      pendingCard = renderCard(extra.skill_ui, false);
    }
    if (extra.itinerary_plans?.id) {
      pendingCard = null;
      addPlanLink(extra.itinerary_plans.id);
    }
  }
  if (pendingCard && !pendingCard.submitted) {
    state.activeCard = pendingCard;
    pendingCard.enable();
  }
}

function setConversation(entry) {
  state.conversation = entry;
  $("current-title").textContent = entry.title || "新对话";
}

async function ensureConversation(title) {
  if (state.conversation) return;
  setConversation(await request("/conversations", { method: "POST", body: { title } }));
  try {
    await refreshHistory();
  } catch (error) {
    if (!state.token) throw error;
    showNotice("对话已建立，历史列表暂时无法刷新。");
  }
}

function addMessage(role, text) {
  welcomeNode()?.remove();
  return bubble(role, text);
}

function welcomeNode() {
  return $("chat").querySelector(".welcome");
}

function activateCard(card) {
  state.activeCard?.disable();
  state.activeCard = card;
  card.enable();
}

async function sendMessage(content, form) {
  if (!state.demo && !state.token) {
    showAuth();
    return false;
  }
  if (state.demo) {
    addMessage("user", content);
    demoReply(form);
    return true;
  }

  await ensureConversation(form?.destination ? "去" + form.destination.slice(0, 60) : content.slice(0, 28));
  const response = await request("/messages", {
    method: "POST", stream: true, body: { conversation_id: state.conversation.id, content, ...(form ? { form } : {}) }
  });
  addMessage("user", content);
  $("confirm-step").hidden = true;
  await readStream(response);
  return true;
}

async function readStream(response, onFrame) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let answer;
  let complete = false;
  let messageError = "";
  $("progress").textContent = "知行正在处理…";

  function handleBlock(block) {
    const payload = block.split(/\r?\n/).filter((line) => line.startsWith("data:"))
      .map((line) => line.slice(5).trimStart()).join("\n");
    if (!payload) return;
    const frame = JSON.parse(payload);
    onFrame?.(frame);
    switch (frame.role) {
      case "assistant": {
        if (!answer) answer = addMessage("assistant", "");
        answer.textContent += typeof frame.content === "string" ? frame.content : "";
        $("confirm-step").hidden = !/确认/.test(answer.textContent);
        scrollChat();
        break;
      }
      case "skills":
        $("progress").textContent = frame.content?.title || "正在查询旅行信息…";
        break;
      case "skill_ui":
        answer = undefined;
        $("confirm-step").hidden = true;
        activateCard(renderCard(frame.content, true));
        break;
      case "itinerary_plans":
        if (frame.content?.status === "success" && frame.content.id) {
          state.activeCard?.disable();
          state.activeCard = null;
          addPlanLink(frame.content.id);
        } else if (!state.latestPlan) {
          setPlanStatus(frame.content?.status === "error" ? "行程清单生成失败。" : "正在生成行程清单…");
        }
        break;
      case "error":
        messageError = typeof frame.content === "string" ? frame.content : "这一步未能完成。";
        break;
      case "end":
        if (frame.code === 401) {
          signOut();
          throw new ApiError("登录已失效，请重新登录。");
        }
        break;
      case "done":
        complete = true;
        if (frame.code >= 500) messageError = "旅行服务处理失败，请稍后重试。";
        else if (frame.code >= 400 && !messageError) messageError = "这一步未能完成，请检查选项后重试。";
        break;
    }
  }

  try {
    for (;;) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      let separator;
      while ((separator = /\r?\n\r?\n/.exec(buffer))) {
        handleBlock(buffer.slice(0, separator.index));
        buffer = buffer.slice(separator.index + separator[0].length);
      }
      if (done) break;
    }
    if (buffer.trim()) handleBlock(buffer);
  } finally {
    reader.releaseLock();
  }
  if (messageError) throw new ApiError(messageError);
  if (!complete) throw new ApiError("回复连接中断，请先查看历史对话，再决定是否重试。");
}

const titles = {
  train_multi_segment: "选择高铁车次", flight_multi_segment: "选择航班",
  driving_multi_segment: "确认自驾路线", hotel_multi_segment: "选择住宿"
};

function price(value, suffix = "") {
  return Number(value) > 0 ? "¥" + value + suffix : "价格待定";
}

function options(segment, kind) {
  const { segment_id } = segment;
  if (kind === "train_multi_segment") {
    return (segment.train_list || []).map((item) => ({
      name: item.trainNo + " · " + item.startTime + "–" + item.endTime,
      detail: [item.startStation + " → " + item.endStation, item.seatType, item.ticketStatus].filter(Boolean).join(" · "),
      price: price(item.price),
      selection: { segment_id, option_id: item.option_id, trainNo: item.trainNo }
    }));
  }
  if (kind === "flight_multi_segment") {
    return (segment.flight_list || []).map((item) => ({
      name: item.flight_no + " · " + item.dep_time + "–" + item.arr_time,
      detail: item.dep_airport + " → " + item.arr_airport,
      price: price(item.price),
      selection: { segment_id, option_id: item.option_id, flight_no: item.flight_no }
    }));
  }
  if (kind === "driving_multi_segment") {
    if (!segment.ok) return [];
    return [{
      name: segment.duration_text || "自驾路线",
      detail: [segment.distance_km != null ? segment.distance_km + " 公里" : "", segment.summary].filter(Boolean).join(" · "),
      selection: { segment_id }
    }];
  }
  if (segment.mode === "brand") {
    return (segment.brand_list || []).map((item) => ({
      name: item.brandName, detail: "品牌建议 · 暂无实时报价",
      selection: { segment_id, mode: "brand", brand_id: item.brand_id }
    }));
  }
  return (segment.hotel_list || []).map((item) => ({
    name: item.hotelName, detail: [item.address, item.totalPrice > 0 ? "全程 " + price(item.totalPrice) : ""].filter(Boolean).join(" · "),
    price: price(item.pricePerNight, " / 晚"),
    selection: { segment_id, mode: "hotel", hotel_id: item.hotel_id }
  }));
}

let cardSequence = 0;
function renderCard(frame, display) {
  const kind = frame?.skill_name;
  const box = node("section", null, "skill-card");
  const segments = frame?.data?.segments || [];
  const cardId = ++cardSequence;
  const selected = new Map();
  const submitted = frame?.submitted?.selections || [];
  const fieldsets = [];
  let active = false;
  let locked = Boolean(frame?.submitted);
  let selectable = 0;

  function update() {
    for (const group of fieldsets) group.disabled = !active || locked || state.busy;
    button.disabled = !active || locked || state.busy || !selectable || selected.size !== selectable;
    button.hidden = !active && !locked;
    button.textContent = locked ? "已确认" : "确认选择";
  }

  box.append(node("h3", titles[kind] || "旅行选项"));
  segments.forEach((segment, index) => {
    const items = options(segment, kind);
    const group = node("fieldset", null, "skill-segment");
    const label = kind === "hotel_multi_segment"
      ? [segment.city, segment.checkInDate, segment.checkOutDate].filter(Boolean).join(" · ")
      : [segment.from + " → " + segment.to, segment.date].filter(Boolean).join(" · ");
    group.append(node("legend", label));
    box.append(group);
    fieldsets.push(group);

    if (!items.length) {
      group.append(node("p", "暂时没有可选结果", "skill-note"));
      return;
    }
    selectable += 1;
    const saved = submitted.find((entry) => entry.segment_id === segment.segment_id);
    items.forEach((item) => {
      const input = node("input");
      input.type = "radio";
      input.name = "card-" + cardId + "-" + index;
      const identity = item.selection.option_id || item.selection.hotel_id || item.selection.brand_id || "";
      const previous = saved?.option_id || saved?.hotel_id || saved?.brand_id || "";
      if (saved ? identity === previous : kind === "driving_multi_segment") {
        input.checked = true;
        selected.set(index, item.selection);
      }
      input.addEventListener("change", () => { selected.set(index, item.selection); update(); });
      const option = node("label", null, "option");
      const details = node("span", null, "option-body");
      details.append(node("strong", item.name));
      if (item.detail) details.append(node("small", item.detail));
      option.append(input, details);
      if (item.price) option.append(node("span", item.price, "option-price"));
      group.append(option);
    });
  });

  const button = node("button", "确认选择", "primary");
  button.type = "button";
  const controls = {
    submitted: locked, update,
    enable() { active = true; update(); },
    disable() { active = false; update(); }
  };
  if (titles[kind]) {
    button.addEventListener("click", () => perform(async () => {
      if (!active || locked || state.activeCard !== controls) return;
      if (state.demo) {
        locked = true;
        demoNext(kind);
        return;
      }
      const response = await request("/skills/" + kind + "/submit", {
        method: "POST", stream: true,
        body: { conversation_id: state.conversation.id, payload: { skill_name: kind, segments: [...selected.values()] } }
      });
      // The backend sends this acknowledgement after accepting the selections.
      await readStream(response, (event) => {
        if (event.role === "assistant" && /^✅ 已确认/.test(event.content)) {
          locked = true;
          update();
        }
      });
      locked = true;
      update();
    }));
    box.append(button);
    update();
  }
  if (display || segments.length) {
    welcomeNode()?.remove();
    appendChat(box);
  }
  return controls;
}

function addPlanLink(id) {
  setPlanStatus("行程清单已生成。", id);
  const button = node("button", "查看行程清单", "secondary plan-link");
  button.type = "button";
  button.addEventListener("click", () => { if (!state.busy) openPlan(id); });
  appendChat(button);
}

function pictureURL(value, isDemo) {
  if (!value) return "";
  try {
    const base = isDemo ? document.baseURI : new URL(apiOrigin || "/", location.href);
    const url = new URL(value, base);
    if (isDemo && url.href === new URL("assets/west-lake.webp", document.baseURI).href) return url.href;
    if (!["http:", "https:"].includes(url.protocol)) return "";
    if ([...url.searchParams.keys()].some((key) => key.toLowerCase() === "key")) return "";
    return url.href;
  } catch {
    return "";
  }
}

async function openPlan(id) {
  const requestId = ++planRequest;
  const isDemo = state.demo;
  const destination = $("plan-content");
  destination.replaceChildren(node("p", "正在加载…"));
  if (!$("plan-dialog").open) $("plan-dialog").showModal();
  try {
    const plan = isDemo ? demoPlan : await request("/itinerary-plans/" + encodeURIComponent(id));
    if (requestId !== planRequest || !$("plan-dialog").open) return;
    destination.replaceChildren(node("h3", plan.title || "我的行程"));
    for (const day of plan.itinerary_list || []) {
      const section = node("section", null, "day");
      section.append(node("h4", day.day));
      for (const item of day.itinerary || []) {
        const slot = node("section", null, "slot");
        slot.append(node("h5", item.time));
        for (const spot of item.scenic_spots_list || []) {
          const card = node("article", null, "spot");
          card.append(node("strong", spot.toponym), node("p", spot.toponym_desc));
          const url = pictureURL(spot.toponym_image, isDemo);
          if (url) {
            const image = node("img");
            image.alt = spot.toponym || "景点照片";
            image.loading = "lazy";
            image.referrerPolicy = "no-referrer";
            image.addEventListener("error", () => image.remove());
            image.src = url;
            card.append(image);
          }
          slot.append(card);
        }
        section.append(slot);
      }
      destination.append(section);
    }
    if (!plan.itinerary_list?.length) destination.append(node("p", "这份清单暂无每日安排。"));
  } catch (error) {
    if (requestId === planRequest) destination.replaceChildren(node("p", error.message, "notice"));
  }
}

function demoReply(form) {
  addMessage("assistant", "这是杭州两日游的演示。选定交通后，可以继续选择住宿。");
  activateCard(renderCard(demoCards[form?.transport_types[0] || "train"], true));
}

function demoNext(kind) {
  state.activeCard?.disable();
  state.activeCard = null;
  if (kind === "hotel_multi_segment") {
    addMessage("assistant", "住宿已确认，看看西湖与大运河两天怎么安排。");
    addPlanLink("demo");
    return;
  }
  addMessage("assistant", "交通已确认。接下来选择住在哪里。");
  activateCard(renderCard(demoCards.hotel, true));
}

$("account").addEventListener("click", () => state.user ? signOut() : showAuth());
$("auth-mode").addEventListener("click", () => setAuthMode(!registerMode));
for (const button of document.querySelectorAll("[data-close]")) {
  button.addEventListener("click", () => $(button.dataset.close).close());
}

$("auth-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const values = new FormData(form);
  const username = values.get("username").trim();
  const body = { username, password: values.get("password") };
  if (registerMode) body.email = values.get("email").trim();
  $("auth-submit").disabled = true;
  $("auth-mode").disabled = true;
  $("auth-error").hidden = true;
  try {
    const result = await request(registerMode ? "/users/register" : "/users/login", { method: "POST", auth: false, body });
    if (!result.access_token) throw new ApiError("登录响应缺少令牌，请检查后端地址。");
    state.token = result.access_token;
    state.user = result.user?.username || username;
    state.demo = false;
    resetChat();
    updateAccount();
    $("auth-dialog").close();
    form.reset();
    await perform(refreshHistory);
  } catch (error) {
    $("auth-error").textContent = error.message;
    $("auth-error").hidden = false;
  } finally {
    $("auth-submit").disabled = false;
    $("auth-mode").disabled = false;
  }
});

$("demo-toggle").addEventListener("click", () => perform(async () => {
  state.demo = !state.demo;
  resetChat();
  updateAccount();
  if (state.demo) {
    $("history").replaceChildren(node("p", "杭州两日游样例"));
    demoReply();
  } else if (state.token) {
    await refreshHistory();
  } else {
    $("history").replaceChildren(node("p", "登录后查看历史对话"));
  }
}));

$("new-trip").addEventListener("click", () => perform(async () => {
  if (!state.token && !state.demo) { showAuth(); return; }
  resetChat();
  if (!state.demo) await refreshHistory();
  $("trip-form").elements.departure_city.focus();
}));

$("message-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const input = $("message");
  const content = input.value.trim();
  if (!content) return;
  perform(async () => {
    if (await sendMessage(content)) input.value = "";
  });
});

$("confirm-step").addEventListener("click", () => perform(() => sendMessage("确认")));
$("open-plan").addEventListener("click", () => { if (!state.busy && state.latestPlan) openPlan(state.latestPlan); });

$("trip-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const values = new FormData(event.currentTarget);
  const form = {
    departure_city: values.get("departure_city").trim(),
    destination: values.get("destination").split(/[、，,；;\n]+/).map((part) => part.trim()).filter(Boolean).join("、"),
    departure_date: values.get("departure_date"),
    travel_days: Number(values.get("travel_days")),
    transport_types: [values.get("transport")],
    auto_confirm: values.has("auto_confirm")
  };
  if (!form.departure_city) { showNotice("请输入出发城市。"); return; }
  const transport = { train: "高铁", flight: "航班", driving: "自驾" }[form.transport_types[0]];
  const destination = form.destination ? "前往" + form.destination : "请推荐目的地";
  const content = [form.departure_date + " 从" + form.departure_city + "出发", destination, form.travel_days + "天", "希望" + transport].join("，");
  perform(() => sendMessage(content, form));
});

updateAccount();

