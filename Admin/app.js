"use strict";
const $ = (s) => document.querySelector(s);
const esc = (s) =>
  String(s)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
const key = location.hash.slice(1) || sessionStorage.getItem("admin");
history.replaceState(null, "", "/");
if (key) sessionStorage.setItem("admin", key);
const icons = {
  Permissions:
    "M4 6h6m4 0h6M4 12h12m4 0h0M4 18h2m4 0h10M10 4v4h4V4zM16 10v4h4v-4zM6 16v4h4v-4z",
  Devices: "M14 16H3V4h18v4M6 20h6m-3-4v4M15 10h7v12h-7z",
  Profiles:
    "M3 20v-2a6 6 0 0112 0v2M9 3a4 4 0 110 8 4 4 0 010-8M17 5a3 3 0 010 6m1 3q4 1 4 6",
  History: "M3 12a9 9 0 109-9Q6 3 3 8m0-5v5h5m4-1v5l4 2",
  Prompts: "M5 3h14v18H5zM9 8h6M9 12h6M9 16h3",
  Tools: "M14 6a5 5 0 01-6 6l-5 5a3 3 0 004 4l5-5a5 5 0 006-6l-3 3-4-4z",
  Models: "M3 12h3l3-9 5 18 4-12 2 3h2",
  Home: "M2 11l10-8 10 8M5 10v11h14V10M10 21v-7h4v7",
  lock: "M5 10h14v11H5zM8 10V7a4 4 0 018 0v3M12 14v3",
  calendar: "M3 5h18v16H3zM7 3v5m10-5v5M3 11h18M8 16h2",
  robot: "M4 8h16v12H4zM12 4v4M10 3h4M2 12v4m20-4v4M9 13v2m6-2v2",
};
function icon(k) {
  return (
    '<svg viewBox="0 0 24 24" stroke="currentColor" stroke-width="1.7" fill="none" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="' +
    icons[k] +
    '"/></svg>'
  );
}
const names = { owner: "Owner", household: "Household", guest: "Guest" };
const interfaces = { echo: "Echo", browser: "Website", android: "Android app" };
const tools = {
  family_calendar: ["Family calendar", "Read only", "calendar"],
  ask_henry: ["Henry", "Personal OpenClaw agent", "robot"],
};
const groups = { Calendars: ["family_calendar"], Agents: ["ask_henry"] };
const pages = [
  "Permissions",
  "Devices",
  "Profiles",
  "History",
  "Prompts",
  "Tools",
  "Models",
];
let base,
  data,
  page = "Permissions",
  promptName = "jarvis",
  toolName = "family_calendar",
  previewDevice,
  timer;
const ids = Object.keys(names);
const view = $("#view");
function toast(text) {
  clearTimeout(timer);
  $("#toast").textContent = text;
  $("#toast").hidden = false;
  timer = setTimeout(() => ($("#toast").hidden = true), 4500);
}
async function request(body, path = "/api/config") {
  const response = await fetch(path, {
    method: body ? "POST" : "GET",
    headers: {
      ...(key ? { Authorization: "Bearer " + key } : {}),
      "X-Jarvis-Admin": "1",
      "Content-Type": "application/json",
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!response.headers.get("content-type")?.includes("application/json"))
    throw Error("Unable to reach Jarvis Admin. Check your network and reload.");
  const result = await response.json();
  if (!response.ok) throw Error(result.error || "Unable to load configuration");
  return result;
}
function person(id) {
  return (
    '<div class="person"><span class="avatar ' +
    id +
    '">' +
    (id === "household" ? icon("Home") : names[id][0]) +
    "</span>" +
    names[id] +
    "</div>"
  );
}
function row(name, sub, k) {
  return (
    '<div class="row"><span class="icon">' +
    icon(k) +
    "</span><div>" +
    esc(name) +
    "<small>" +
    esc(sub) +
    "</small></div></div>"
  );
}
function pill(label, kind = "") {
  return '<span class="pill ' + kind + '">' + esc(label) + "</span>";
}
function changes() {
  const result = [];
  if (!data) return result;
  for (const id of ids) {
    for (const [k, [label, sub]] of Object.entries(tools)) {
      const on = data.policy.profiles[id].includes(k);
      if (on !== base.policy.profiles[id].includes(k))
        result.push(
          (on ? "Enable " : "Disable ") +
            label +
            " (" +
            sub +
            ") for " +
            names[id],
        );
    }
  }
  function diff(a, b, prefix) {
    for (const k of new Set([...Object.keys(a), ...Object.keys(b)])) {
      if (JSON.stringify(a[k]) !== JSON.stringify(b[k]))
        result.push(
          prefix +
            " · " +
            k +
            " " +
            (k in b ? (k in a ? "updated" : "added") : "removed"),
        );
    }
  }
  diff(base.policy.devices, data.policy.devices, "Device");
  diff(base.models, data.models, "Model");
  diff(base.tools, data.tools, "Tool description");
  diff(base.prompts, data.prompts, "Prompt");
  return result;
}
function sync() {
  const n = changes().length;
  $("#undo").hidden = !n;
  $("#save").disabled = !n;
  $("#state").textContent = n
    ? n + " unsaved change" + (n === 1 ? "" : "s")
    : "No changes";
}
function dialog(title, fields, action, apply) {
  $("#fields").innerHTML = "<h2>" + esc(title) + "</h2>" + fields;
  $("#apply").textContent = action;
  $("#form").onsubmit = async (e) => {
    e.preventDefault();
    $("#apply").disabled = true;
    try {
      await apply(Object.fromEntries(new FormData(e.target)));
      $("dialog").close();
      render();
    } catch (err) {
      let warn = $("#warn");
      if (!warn) {
        warn = document.createElement("p");
        warn.id = "warn";
        $("#fields").append(warn);
      }
      warn.textContent = err.message;
    } finally {
      $("#apply").disabled = false;
    }
  };
  $("dialog").showModal();
}
$("#cancel").onclick = () => $("dialog").close();
$("#save").onclick = () =>
  dialog(
    "Review changes",
    "<ul>" +
      changes()
        .map((x) => "<li>" + esc(x) + "</li>")
        .join("") +
      "</ul><p>" +
      (data.workspace
        ? "Save to the " + data.workspace.environment + " draft. Running devices will change only after deployment."
        : "Save these changes to the local checkout. Running services stay on their current builds.") +
      "</p>",
    data.workspace ? "Save draft" : "Save files",
    async () => {
      base = await request(data);
      data = structuredClone(base);
      toast(data.workspace ? "Draft saved. Running devices are unchanged." : "Saved locally. Build and test before deployment.");
    },
  );
$("#undo").onclick = () => {
  data = structuredClone(base);
  render();
};
window.onbeforeunload = (e) => {
  if (changes().length) {
    e.preventDefault();
    e.returnValue = true;
  }
};
function title(text, description, extra = "") {
  return (
    '<div class="title"><div><h1>' +
    esc(text) +
    "</h1><p>" +
    esc(description) +
    "</p></div>" +
    extra +
    "</div>"
  );
}
function options(values, value) {
  return Object.entries(values)
    .map(
      ([k, v]) =>
        '<option value="' +
        esc(k) +
        '" ' +
        (value === k ? "selected" : "") +
        ">" +
        esc(v) +
        "</option>",
    )
    .join("");
}
function matrix(body) {
  return (
    '<div class="box"><table class="matrix"><thead><tr><th>Capability</th>' +
    ids.map((k) => "<th>" + person(k) + "</th>").join("") +
    "</tr></thead><tbody>" +
    body +
    "</tbody></table></div>"
  );
}
const locked =
  '<span class="quiet" title="Owner only">' + icon("lock") + " Locked</span>";
function permissions() {
  let html = "";
  for (const [group, list] of Object.entries(groups)) {
    html += '<tr><th class="group" colspan="4">' + group + "</th></tr>";
    for (const tool of list) {
      if (!(tool in data.tools)) continue;
      const [name, sub, k] = tools[tool];
      html += "<tr><td>" + row(name, sub, k) + "</td>";
      for (const id of ids) {
        const on = data.policy.profiles[id].includes(tool);
        html +=
          "<td>" +
          (tool === "ask_henry" && id !== "owner"
            ? locked
            : '<button class="switch" role="switch" aria-label="' +
              names[id] +
              " · " +
              esc(name + " " + sub) +
              '" aria-checked="' +
              on +
              '" data-tool="' +
              tool +
              '" data-id="' +
              id +
              '"></button>') +
          "</td>";
      }
      html += "</tr>";
    }
  }
  view.innerHTML =
    title(
      "Permissions",
      "Choose which tools each profile can use on its paired devices.",
    ) +
    matrix(html) +
    '<div class="legend">' +
    icon("lock") +
    " Only Owner can use Henry. Shared credentials always use the Household profile.</div>";
  view.querySelectorAll("[data-tool]").forEach(
    (b) =>
      (b.onclick = () => {
        const { id, tool } = b.dataset;
        const list = data.policy.profiles[id];
        if (list.includes(tool)) list.splice(list.indexOf(tool), 1);
        else list.push(tool);
        list.sort(
          (a, b) =>
            Object.keys(tools).indexOf(a) - Object.keys(tools).indexOf(b),
        );
        b.setAttribute("aria-checked", list.includes(tool));
        sync();
      }),
  );
}
function devices() {
  const devices = data.policy.devices;
  view.innerHTML =
    title(
      "Devices",
      "Assign each device to a profile and room.",
      '<button id="add">+ Add device</button>',
    ) +
    '<div class="box"><table><tr><th>Device</th><th>Room</th><th>Environment</th><th>Profile</th><th></th></tr>' +
    Object.entries(devices)
      .map(
        ([k, d]) =>
          "<tr><td>" +
          row(d.name, interfaces[d.interface], "Devices") +
          "</td><td>" +
          esc(d.room) +
          "</td><td>" +
          pill(
            d.environment === "live" ? "Live" : "Staging",
            d.environment === "live" ? "yes" : "warn",
          ) +
          "</td><td>" +
          names[d.profile] +
          '</td><td><button data-device="' +
          esc(k) +
          '">Edit</button></td></tr>',
      )
      .join("") +
    "</table></div><p>This is the configured inventory. Changing a device’s profile, interface or environment requires a new credential after deployment.</p>";
  function edit(k) {
    const d = devices[k] || {
      room: "",
      name: "",
      interface: "browser",
      environment: data.workspace?.environment || "live",
      profile: "household",
    };
    let body =
      '<label>Device ID<input name="id" required pattern="[a-z0-9][a-z0-9\\-]{0,47}" value="' +
      esc(k) +
      '" ' +
      (k ? "readonly" : "") +
      ' placeholder="bedroom-dot"></label>';
    for (const field of ["name", "room"])
      body +=
        "<label>" +
        field[0].toUpperCase() +
        field.slice(1) +
        '<input name="' +
        field +
        '" required maxlength="60" value="' +
        esc(d[field]) +
        '"></label>';
    for (const [label, items] of Object.entries({
      interface: interfaces,
      environment: data.workspace
        ? { [data.workspace.environment]: data.workspace.environment }
        : { live: "Live", staging: "Staging" },
      profile: names,
    }))
      body +=
        "<label>" +
        label[0].toUpperCase() +
        label.slice(1) +
        '<select name="' +
        label +
        '">' +
        options(items, d[label]) +
        "</select></label>";
    if (k) body += '<button type="button" id="remove">Remove device</button>';
    dialog(
      k ? "Edit device" : "Add device",
      body,
      "Apply",
      ({ id, ...device }) => {
        if (!k && id in devices) throw Error("That ID is already in use.");
        devices[id] = device;
      },
    );
    if (k)
      $("#remove").onclick = () => {
        delete devices[k];
        $("dialog").close();
        render();
      };
  }
  $("#add").onclick = () => edit("");
  view
    .querySelectorAll("[data-device]")
    .forEach((b) => (b.onclick = () => edit(b.dataset.device)));
}
function profiles() {
  view.innerHTML =
    title(
      "Profiles",
      "Each paired device uses one profile for the entire conversation.",
    ) +
    '<div class="grid">' +
    ids
      .map(
        (id) =>
          '<div class="box pad">' +
          person(id) +
          "<p>" +
          esc(data.prompts["profiles/" + id]) +
          "</p><h2>" +
          data.policy.profiles[id].length +
          " enabled tools</h2><p>" +
          Object.values(data.policy.devices)
            .filter((d) => d.profile === id)
            .map((d) => esc(d.name))
            .join(", ")
            .replace(/^$/, "No devices assigned") +
          '</p><button data-profile="' +
          id +
          '">Edit instructions</button></div>',
      )
      .join("") +
    "</div>";
  view.querySelectorAll("[data-profile]").forEach(
    (b) =>
      (b.onclick = () => {
        promptName = "profiles/" + b.dataset.profile;
        page = "Prompts";
        render();
      }),
  );
}
function historyPage() {
  view.innerHTML =
    title(
      "History access",
      "Private background work stays with the owner profile.",
    ) +
    matrix(
      "<tr><td>" +
        row(
          "Henry jobs and replies",
          "Includes pending work and retained results",
          "History",
        ) +
        "</td><td>" +
        pill("Owner only", "yes") +
        "</td><td>" +
        icon("lock") +
        "</td><td>" +
        icon("lock") +
        "</td></tr>",
    ) +
    '<div class="box pad"><h2>Conversation history</h2><p>The intended sharing rules below are for a future archive. Jarvis Admin does not collect conversations.</p></div>' +
    matrix(
      ["household", "owner", "guest"]
        .map(
          (space) =>
            "<tr><td>" +
            row(
              names[space],
              space === "household"
                ? "Shared across profiles"
                : "Private history",
              "History",
            ) +
            "</td>" +
            ids
              .map(
                (id) =>
                  "<td>" +
                  (space === id
                    ? pill("Read & write")
                    : space === "household"
                      ? pill("Read only")
                      : icon("lock")) +
                  "</td>",
              )
              .join("") +
            "</tr>",
        )
        .join(""),
    );
}
function bindEditor(selector, collection, key, changed) {
  const editor = $(selector);
  editor.value = collection[key];
  editor.oninput = () => {
    collection[key] = editor.value;
    sync();
    changed?.();
  };
}

function prompts() {
  const labels = {
    jarvis: "Jarvis · shared voice",
    ...Object.fromEntries(
      ids.map((id) => ["profiles/" + id, names[id] + " · profile"]),
    ),
    luna: "Luna · shared tool selection",
    "tools/family-live": "Family calendar · GPT Live",
    "tools/family": "Family calendar · Luna",
  };
  const devices = Object.entries(data.policy.devices);
  const matching = devices.filter(
    ([, d]) => promptName === "profiles/" + d.profile,
  );
  if (matching.length && !matching.some(([id]) => id === previewDevice))
    previewDevice = matching[0][0];
  view.innerHTML =
    title(
      "Prompts",
      "Every device uses Jarvis, one profile and the tools enabled for that profile. Luna chooses among those tools.",
    ) +
    '<div class="box pad"><label>Prompt file<br><select id="prompt">' +
    options(Object.fromEntries(Object.entries(labels).filter(([k]) => k in data.prompts)), promptName) +
    '</select></label><textarea spellcheck="false" aria-label="Markdown source" id="source"></textarea><details><summary>Preview assembled startup instructions</summary><select aria-label="Preview device" id="preview">' +
    options(
      Object.fromEntries(
        devices.map(([id, d]) => [id, d.name + " · " + names[d.profile]]),
      ),
      previewDevice,
    ) +
    "</select><pre></pre></details></div>";
  let revision = 0;
  const output = $("pre");
  async function preview() {
    const current = ++revision;
    previewDevice = $("#preview").value;
    if (!previewDevice) {
      output.textContent = "Add a device first.";
      return;
    }
    try {
      const { live, responses } = await request(
        { config: data, device: previewDevice },
        "/api/preview",
      );
      if (current !== revision) return;
      output.textContent = [
        "Jarvis · " + live.model,
        live.instructions,
        ...(responses.tools.length
          ? ["Luna · " + responses.model, responses.instructions]
          : ["Luna is disabled for this session."]),
        ...responses.tools.map((t) => t.name + " · " + t.description),
      ].join("\n\n");
    } catch (error) {
      if (current === revision) output.textContent = error.message;
    }
  }
  bindEditor("#source", data.prompts, promptName, preview);
  $("#prompt").onchange = (e) => {
    promptName = e.target.value;
    prompts();
  };
  $("#preview").onchange = preview;
  preview();
}

function toolPage() {
  const enabled = ids
    .filter((id) => data.policy.profiles[id].includes(toolName))
    .map((id) => names[id]);
  view.innerHTML =
    title(
      "Tools",
      "Jarvis and Luna share each tool description. Change access in Permissions.",
    ) +
    '<div class="box pad"><label>Tool<br><select id="tool">' +
    options(
      Object.fromEntries(
        Object.entries(tools)
          .filter(([id]) => id in data.tools)
          .map(([id, [name, sub]]) => [id, name + " · " + sub]),
      ),
      toolName,
    ) +
    "</select></label><p>" +
    esc(
      enabled.length
        ? "Enabled for " + enabled.join(", ")
        : "Disabled for all profiles",
    ) +
    '</p><label>Description<textarea id="description"></textarea></label>' +
    (toolName === "ask_henry"
      ? '<label>Instructions for Henry<textarea id="henry"></textarea></label><p>Jarvis attaches the conversation, latest request, related work and delivery instructions automatically.</p>'
      : "") +
    "</div>";
  $("#tool").onchange = (e) => {
    toolName = e.target.value;
    toolPage();
  };
  bindEditor("#description", data.tools, toolName);
  if (toolName === "ask_henry")
    bindEditor("#henry", data.prompts, "tools/henry");
}

function models() {
  view.innerHTML =
    title(
      "Models",
      "One set of defaults for the website, Echo and Android app.",
    ) +
    '<div class="box pad">' +
    Object.entries({
      live: "GPT Live",
      responses: "Responses model",
      voice: "Voice",
    })
      .map(
        ([k, label]) =>
          "<label>" +
          label +
          '<input data-model="' +
          k +
          '" value="' +
          esc(data.models[k]) +
          '"></label>',
      )
      .join("") +
    "</div>";
  view.querySelectorAll("[data-model]").forEach(
    (b) =>
      (b.oninput = () => {
        data.models[b.dataset.model] = b.value;
        sync();
      }),
  );
}
function render() {
  $("nav").innerHTML = pages
    .map(
      (p) =>
        '<button class="' +
        (p === page ? "selected" : "") +
        '" data-page="' +
        p +
        '">' +
        icon(p) +
        p +
        "</button>",
    )
    .join("");
  $("nav")
    .querySelectorAll("button")
    .forEach(
      (b) =>
        (b.onclick = () => {
          page = b.dataset.page;
          render();
        }),
    );
  $("#crumb").innerHTML = "Workspace &nbsp; / <b>" + page + "</b>";
  ({
    Permissions: permissions,
    Devices: devices,
    Profiles: profiles,
    History: historyPage,
    Prompts: prompts,
    Tools: toolPage,
    Models: models,
  })[page]();
  sync();
}
sync();
request()
  .then((result) => {
    if (result.workspace) {
      const { environment, commit } = result.workspace;
      const label = environment === "live" ? "Live" : "Staging";
      const badge = document.createElement("span");
      badge.className = "workspace " + environment;
      badge.textContent = label + " draft · " + commit.slice(0, 7);
      $(".brand").append(badge);
      $(".local b").textContent = label + " draft";
      $(".local small").textContent = "Separate from running devices";
      document.title = "Jarvis Admin · " + label + " draft";
    }
    base = result;
    data = structuredClone(result);
    render();
  })
  .catch((err) => (view.textContent = err.message));
