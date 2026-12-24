"use strict";
(() => {
  const tg = window.Telegram && window.Telegram.WebApp;
  const $ = (id) => document.getElementById(id);
  const ERRORS = {
    init_data_invalid: "Откройте кабинет кнопкой в чате с ботом.",
    init_data_expired: "Вход устарел. Закройте кабинет и откройте его снова.",
    session_invalid: "Вход устарел. Закройте кабинет и откройте его снова.",
    session_expired: "Вход устарел. Закройте кабинет и откройте его снова.",
  };
  let session = "";
  let forms = {};
  let busy = false;
  let shown = "cpm:menu";

  const make = (tag, props = {}, ...children) => {
    const node = Object.assign(document.createElement(tag), props);
    node.append(...children);
    return node;
  };

  async function call(path, body) {
    const response = await fetch(`/clientplatform/cockpit/api/${path}`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(ERRORS[data.detail] || (typeof data.detail === "string" && data.detail) || "Не получилось. Попробуйте ещё раз.");
    return data;
  }

  function say(...texts) {
    $("screen").replaceChildren(...texts.map((text) => make("p", { textContent: text })));
    $("screen").focus({ preventScroll: true });
    window.scrollTo(0, 0);
  }

  function openLink(url) {
    if (/^https:\/\/t\.me\//i.test(url)) tg.openTelegramLink(url);
    else if (/^https:\/\//i.test(url)) tg.openLink(url);
  }

  function button(item) {
    const node = make("button", { type: "button", textContent: String(item.text || "") });
    if (item.callback_data) node.onclick = () => act({ press: item.callback_data });
    else if (item.url) node.onclick = () => openLink(String(item.url));
    else return null;
    return node;
  }

  function field(item, args) {
    if (item.kind === "screen_arg") return make("input", { type: "hidden", name: item.name, value: args[0] || "" });
    let input;
    if (item.kind === "select") input = make("select", {}, ...item.options.map(([value, label]) => make("option", { value, textContent: label })));
    else if (item.kind === "textarea") input = make("textarea", { rows: 4 });
    else input = make("input", { type: { datetime: "datetime-local", number: "number" }[item.kind] || "text" });
    if (item.kind === "money") input.inputMode = "decimal";
    if (item.max) input.maxLength = item.max;
    if (item.default) input.value = item.default;
    input.name = item.name;
    input.required = !item.optional;
    return make("label", {}, item.label, input);
  }

  function showForms() {
    const [name, ...args] = shown.replace(/^cpm:/, "").split(":");
    const nodes = Object.entries(forms).filter(([, form]) => shown.startsWith("cpm:") && form.screens.includes(name)).map(([id, form]) => {
      const node = make("form", {}, ...form.fields.map((item) => field(item, args)), make("button", { type: "submit", textContent: "Сохранить" }));
      node.onsubmit = (event) => {
        event.preventDefault();
        act({ form: id, values: Object.fromEntries(new FormData(node)) });
      };
      return make("details", {}, make("summary", { textContent: form.title }), node);
    });
    $("forms").replaceChildren(...nodes);
  }

  async function act(request) {
    if (busy) return;
    busy = true;
    document.body.setAttribute("aria-busy", "true");
    try {
      const { replies } = await call("act", { session, request_id: crypto.randomUUID(), ...request });
      if (request.press) shown = request.press;
      say(...(replies.length ? replies.map((reply) => reply.text) : ["Ответ пришёл в чат с ботом или действие для Вас недоступно."]));
      const rows = replies.flatMap((reply) => (reply.reply_markup && reply.reply_markup.inline_keyboard) || []);
      const lines = rows.map((row) => row.map(button).filter(Boolean)).filter((row) => row.length).map((row) => make("div", { className: "line" }, ...row));
      if (!lines.length) lines.push(make("div", { className: "line" }, ...(request.press ? [] : [button({ text: "⬅️ Назад", callback_data: shown })]), button({ text: "🏠 Главное меню", callback_data: "cpm:menu" })));
      $("buttons").replaceChildren(...lines);
      showForms();
    } catch (error) {
      if (request.form) $("screen").append(make("p", { textContent: error.message }));
      else say(error.message);
      window.scrollTo(0, 0);
    } finally {
      busy = false;
      document.body.removeAttribute("aria-busy");
    }
  }

  $("command").onsubmit = (event) => {
    event.preventDefault();
    const text = $("command-text").value.trim();
    if (!text) return;
    $("command-text").value = "";
    act({ text });
  };

  (async () => {
    if (!tg || !tg.initData) return say(ERRORS.init_data_invalid);
    tg.ready();
    tg.expand();
    try {
      ({ session, forms } = await call("open", { init_data: tg.initData }));
    } catch (error) {
      return say(error.message);
    }
    await act({ press: shown });
  })();
})();
