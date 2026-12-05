// Shared data view. Querying coverage is separate from asking the queue to fill it.
import { api } from "./api.js";
import { esc } from "./format.js";
import { t } from "./i18n.js";
import { chooseLibraryPath } from "./library.js";

const iso = (stamp) => stamp == null ? "—" : new Date(stamp).toISOString().replace("T", " ").slice(0, 16);
const attrs = (text) => esc(text ?? "");
const status = (name) => t("dataLib.status." + name);

function field(label, name, value = "", options = "") {
  return '<label class="library-field">' + t("dataLib." + label) + '<input class="input" name="' + name +
    '" value="' + attrs(value) + '" ' + options + '></label>';
}

function identity() {
  return [
    field("venue", "venue", "binance", "required"), field("market", "market", "spot", "required"),
    field("symbol", "symbol", "BTCUSDT", "required"), field("kind", "kind", "kline", "required"),
    field("interval", "interval", "1m", "required"), field("variant", "variant", "exchange", "required"),
  ].join("");
}

function ranges(spans) {
  if (!spans?.length) return "—";
  const lines = spans.slice(0, 7).map(([a,b]) => iso(a) + " → " + iso(b));
  if (spans.length > 7) lines.push("+" + (spans.length - 7));
  return lines.join(" · ");
}

export function mountDataLibrary(container, dataset) {
  container.innerHTML = [
    '<div class="data-library-head"><div><h2>' + t("dataLib.title") + '</h2><p class="muted" data-library-root dir="ltr"></p><p class="muted" data-library-stats></p></div>',
    '<input class="input data-library-search" type="search" aria-label="' + attrs(t("dataLib.search")) + '" placeholder="' + attrs(t("dataLib.search")) + '"></div>',
    '<div class="data-library-tools">',
    '<details class="card data-library-tool"><summary>' + t("dataLib.resolve") + '</summary>',
    '<form data-library-query><div class="data-library-fields">' + identity() +
      field("start", "start", "", 'required placeholder="2026-01-01"') + field("end", "end", "", 'required placeholder="2026-01-02"') + '</div>',
    '<div class="library-actions"><button type="submit" class="btn btn-primary">' + t("dataLib.check") + '</button>' +
    '<button type="submit" class="btn" value="acquire">' + t("dataLib.acquire") + '</button></div>',
    '<div data-resolution aria-live="polite"></div></form></details>',
    '<details class="card data-library-tool"><summary>' + t("dataLib.register") + '</summary>',
    '<form data-library-register><div class="data-library-fields">' + identity() +
      field("path", "path", "", "required") + field("source", "source") + field("timeColumn", "column") +
      '<label class="library-field">' + t("dataLib.timeUnit") + '<select class="input" name="unit"><option>ms</option><option>s</option><option>us</option><option>ns</option><option>iso</option></select></label>' +
      '<label class="library-field">' + t("dataLib.storage") + '<select class="input" name="storage"><option value="reference">' + t("dataLib.reference") +
      '</option><option value="managed">' + t("dataLib.managed") + '</option></select></label>' +
      '<label class="data-library-regular"><input type="checkbox" name="regular"> ' + t("dataLib.regular") + '</label>' +
      '<label class="library-field data-library-mapping">' + t("dataLib.columns") + '<textarea class="input" rows="2" name="columns" placeholder="' +
      attrs('{"close":"close","quote_volume":"qav"}') + '"></textarea></label></div>',
    '<div class="library-actions"><button type="submit" class="btn btn-primary">' + t("dataLib.register") + '</button>' +
      '<button type="button" class="btn" data-library-browse>' + t("library.browse") + '</button>' +
      '<button type="button" class="btn" data-library-import>' + t("dataLib.research") + '</button></div>',
    '<div data-registration aria-live="polite"></div></form></details></div>',
    '<div class="card table-card"><div style="overflow:auto"><table class="tbl data-library-table"></table></div></div>',
    '<div class="card data-library-detail" hidden></div>',
  ].join("");

  const root = container.querySelector("[data-library-root]");
  const table = container.querySelector("table");
  const detail = container.querySelector(".data-library-detail");
  const filter = container.querySelector("input[type=search]");
  const query = container.querySelector("[data-library-query]");
  const registration = container.querySelector("[data-library-register]");
  const result = container.querySelector("[data-resolution]");
  const registered = container.querySelector("[data-registration]");
  let items = [], chosen = dataset || "", stopped = false, timer, request = 0, closePicker;

  function renderDetail(item) {
    detail.hidden = !item;
    if (!item) return;
    detail.innerHTML = [
      '<h3>' + attrs(item.key.symbol) + ' · ' + attrs(item.key.kind) + ' · ' + attrs(item.key.interval) + '</h3>',
      '<dl class="kv">',
      ...[[t("dataLib.id"), item.id],[t("dataLib.path"),item.path],[t("dataLib.source"),item.source],
         [t("dataLib.format"),item.format],[t("data.col.file"),(item.size / 1048576).toFixed(2) + " MB"],
         [t("data.col.holes"),item.known_holes ?? t("data.notChecked")],[t("dataLib.revision"),item.sha256 || item.revision],
         [t("dataLib.columns"),JSON.stringify(item.columns || {})],
         [t("dataLib.provenance"),item.provenance && Object.keys(item.provenance).length ? JSON.stringify(item.provenance) : ""]].map(([key,value]) =>
         '<dt>' + attrs(key) + '</dt><dd dir="ltr">' + attrs(value ?? "—") + '</dd>'),
      '</dl>',
      item.state === "ready" ? '<a class="btn btn-sm" href="' + attrs(item.file_url) + '" download>' + t("dataLib.file") + '</a>' : "",
    ].join("");
  }

  function draw() {
    const term = filter.value.trim().toLowerCase();
    const rows = items.filter((item) => [...Object.values(item.key), item.id, item.path, item.source].join(" ").toLowerCase().includes(term));
    const columns = ["symbol", "venue", "market", "kind", "interval", "start", "end", "storage", "format", "state"];
    table.innerHTML = '<thead><tr>' + columns.map((key) => '<th>' + t("dataLib." + key) + '</th>').join("") + '</tr></thead><tbody>' +
      (rows.length ? rows.map((item) => '<tr><td><button class="btn btn-ghost btn-sm" data-library-dataset="' + attrs(item.id) + '">' +
        attrs(item.key.symbol) + '</button></td>' + [item.key.venue,item.key.market,item.key.kind,item.key.interval,
        iso(item.first_ms),iso(item.last_ms),t("dataLib." + item.storage),item.format,status(item.state)]
        .map((v) => '<td>' + attrs(v) + '</td>').join("") + '</tr>').join("") :
        '<tr><td colspan="10" class="empty">' + t("data.empty") + '</td></tr>') + '</tbody>';
    renderDetail(items.find((item) => item.id === chosen));
  }

  async function refresh() {
    const catalog = await api.dataCatalog();
    if (stopped) return;
    items = catalog.datasets;
    root.textContent = catalog.root;
    const managed = new Map(items.filter(item => item.storage === "managed" && item.state === "ready")
      .map(item => [item.path, item.size]));
    const bytes = [...managed.values()].reduce((total, value) => total + value, 0);
    container.querySelector("[data-library-stats]").textContent = t("dataLib.stats", {
      count: items.length, references: items.filter(item => item.storage === "reference").length,
      managed: (bytes / 1048576).toFixed(2),
    });
    draw();
  }

  function renderResolution(resolution, title, reason = "") {
    const datasets = Object.fromEntries(resolution.datasets.map((item) => [item.id, item]));
    const entries = resolution.parts.map((part) => {
      const item = datasets[part.dataset_id];
      return '<li><b>' + attrs(item.name) + '</b> ' + attrs(ranges(part.ranges)) +
        (part.aggregate_to ? ' · ' + t("dataLib.aggregate", { interval: attrs(part.aggregate_to) }) : '') + '</li>';
    });
    const claims = (resolution.waiting_on_claims || []).map(claim =>
      '<li><b>' + attrs(claim.owner) + '</b> <bdi dir="ltr">' + attrs(ranges(claim.ranges)) + '</bdi></li>');
    result.innerHTML = '<p><b>' + attrs(title) + '</b>' + (reason ? ' · ' + attrs(reason) : '') + '</p>' +
      (entries.length ? '<ul>' + entries.join("") + '</ul>' : '') +
      '<p>' + t("dataLib.gaps") + ' <bdi dir="ltr">' + attrs(ranges(resolution.missing)) + '</bdi></p>' +
      (claims.length ? '<p>' + t("dataLib.reserved") + '</p><ul>' + claims.join("") + '</ul>' : '');
  }

  function pollJob(id, token, body) {
    timer = setTimeout(async () => {
      try {
        const job = await api.dataAcquisition(id);
        if (stopped || token !== request) return;
        if (["queued", "running"].includes(job.status)) {
          result.textContent = status(job.status) + " · " + id.slice(0, 8);
          pollJob(id, token, body);
          return;
        }
        const resolution = await api.dataResolve(body);
        if (stopped || token !== request) return;
        const notes = job.errors.map((entry) => entry.message);
        if (job.recently_empty?.length) notes.push(t("dataLib.recentlyEmpty") + " " + ranges(job.recently_empty));
        renderResolution(resolution, status(job.status), notes.join(" · "));
        await refresh();
      } catch (error) {
        if (!stopped && token === request) result.textContent = error.message;
      }
    }, 1000);
  }

  query.addEventListener("submit", async (event) => {
    event.preventDefault();
    const token = ++request;
    clearTimeout(timer);
    const body = Object.fromEntries(new FormData(query));
    const acquire = event.submitter?.value === "acquire";
    result.textContent = t("common.loading");
    try {
      const data = await (acquire ? api.dataAcquire(body) : api.dataResolve(body));
      if (stopped || token !== request) return;
      if (acquire) {
        renderResolution(data.resolution, status(data.status), data.reason);
        if (data.job) pollJob(data.job.id, token, body);
      } else {
        renderResolution(data, status(data.status));
      }
    } catch (error) {
      if (!stopped && token === request) result.textContent = error.message;
    }
  });

  registration.addEventListener("submit", async (event) => {
    event.preventDefault();
    const entries = Object.fromEntries(new FormData(registration));
    const button = event.submitter;
    if (button) button.disabled = true;
    registered.textContent = t("common.loading");
    try {
      const { column, unit, columns, regular, ...data } = entries;
      const item = await api.dataRegister({ ...data, timestamp: column ? { column, unit } : {},
        columns: columns ? JSON.parse(columns) : {}, regular: Boolean(regular) });
      if (stopped) return;
      chosen = item.id;
      registered.textContent = status(item.reused ? "reused" : "registered") + " · " + item.id;
      await refresh();
    } catch (error) {
      if (!stopped) registered.textContent = error.message;
    } finally {
      if (button) button.disabled = false;
    }
  });

  container.querySelector("[data-library-browse]").addEventListener("click", () => {
    closePicker?.();
    closePicker = chooseLibraryPath({ title: t("dataLib.path"), kind: "data", submit: ({ path }) => {
      registration.elements.path.value = path;
    } });
  });
  container.querySelector("[data-library-import]").addEventListener("click", () => {
    closePicker?.();
    closePicker = chooseLibraryPath({ title: t("dataLib.research"), submit: async ({ path }) => {
      const data = await api.dataImportResearch(path);
      if (stopped) return;
      registered.textContent = t("dataLib.imported", { count: data.datasets.length, errors: data.errors.length });
      await refresh();
    } });
  });
  filter.addEventListener("input", draw);
  table.addEventListener("click", (event) => {
    const action = event.target.closest("[data-library-dataset]");
    if (!action) return;
    chosen = action.dataset.libraryDataset;
    renderDetail(items.find((item) => item.id === chosen));
  });
  refresh().catch((error) => { if (!stopped) root.textContent = error.message; });
  return { refresh, destroy() { stopped = true; clearTimeout(timer); closePicker?.(); } };
}
