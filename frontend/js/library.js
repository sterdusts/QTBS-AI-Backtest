// File references use local paths on the QTBS server. The picker reads one folder at a time.
import { api } from "./api.js";
import { esc } from "./format.js";
import { icon } from "./icons.js";
import { t } from "./i18n.js";

// "F:\a\b" -> [["F:\", "F:\"], ["a", "F:\a"], ["b", "F:\a\b"]]; "/home/x" -> [["/", "/"], ["home", "/home"], ["x", "/home/x"]]
function crumbs(path) {
  if (!path) return [];
  const sep = path.includes("\\") ? "\\" : "/";
  const parts = path.split(/[\\/]+/).filter(Boolean);
  const out = [];
  let acc = "";
  if (path.startsWith("/")) { acc = "/"; out.push(["/", "/"]); }
  parts.forEach((part, i) => {
    if (i === 0 && /^[A-Za-z]:$/.test(part)) { acc = part + sep; out.push([acc, acc]); return; }
    acc = acc.endsWith(sep) ? acc + part : acc + sep + part;
    out.push([part, acc]);
  });
  return out;
}

const driveOf = (path) => (/^[A-Za-z]:/.test(path || "") ? path.slice(0, 2).toUpperCase() : "");

export function chooseLibraryPath({ title, kind = "folder", strategy = false, initial = "", defaultPath = "", submit }) {
  const dialog = document.createElement("dialog");
  dialog.className = "library-dialog card";
  dialog.innerHTML = [
    '<form class="library-form">',
    '<div class="library-dialog-head"><h2 id="library-dialog-title">' + esc(title) + '</h2>' +
      '<button type="button" class="btn btn-ghost btn-sm icon-btn" data-picker="cancel" aria-label="' + esc(t("common.close")) + '">' + icon("x") + '</button></div>',
    strategy ? '<label class="library-field">' + t("library.name") + '<input class="input" name="title" required maxlength="120"></label>' : "",
    '<label class="library-field">' + t(strategy ? "library.saveAt" : "library.path") +
      '<div class="library-path"><input class="input" name="path" value="' + esc(initial) + '" placeholder="' +
      esc(strategy ? defaultPath : t("library.pathHint")) + '" spellcheck="false" autocomplete="off"><button type="button" class="btn" data-picker="browse">' + t("library.browse") + '</button></div></label>',
    '<div class="library-browser">',
    '<div class="library-picker-nav" aria-label="' + esc(t("library.folders")) + '"></div>',
    '<div class="library-picker-list" aria-label="' + esc(t("library.localFiles")) + '"></div>',
    '</div>',
    '<p class="library-error" role="alert" hidden></p>',
    '<div class="library-dialog-actions"><span class="library-chosen" dir="ltr"></span><button type="button" class="btn" data-picker="cancel">' + t("library.cancel") +
      '</button><button type="submit" class="btn btn-primary">' + t(strategy ? "studio.new" : "library.confirm") + '</button></div>',
    '</form>',
  ].join("");
  dialog.setAttribute("aria-labelledby", "library-dialog-title");
  const form = dialog.querySelector("form");
  const pathInput = form.elements.path;
  const nav = dialog.querySelector(".library-picker-nav");
  const list = dialog.querySelector(".library-picker-list");
  const error = dialog.querySelector(".library-error");
  const chosen = dialog.querySelector(".library-chosen");
  const send = form.querySelector("[type=submit]");
  let request = 0;

  function showError(message) {
    error.textContent = message;
    error.hidden = !message;
  }

  function showChosen() {
    const value = pathInput.value.trim() || (strategy ? defaultPath : "");
    chosen.textContent = value;
    chosen.title = value;
  }

  async function browse(path, choose = false, fallback = null) {
    const token = ++request;
    showError("");
    list.setAttribute("aria-busy", "true");
    try {
      const view = await api.libraryBrowse(path, kind);
      if (token !== request || !dialog.open) return;
      if (choose && kind === "folder") pathInput.value = view.path;
      showChosen();
      const drive = driveOf(view.path);
      const trail = crumbs(view.path);
      const sep = view.path.includes("\\") ? "\\" : "/";
      nav.innerHTML = [
        '<button type="button" class="btn btn-ghost btn-sm icon-btn" ' + (view.parent ? 'data-dir="' + esc(view.parent) + '"' : "disabled") +
          ' title="' + esc(t("library.up")) + '" aria-label="' + esc(t("library.up")) + '">' + icon("chevronRight", "up") + '</button>',
        '<div class="library-crumbs" dir="ltr">' + trail.map(([label, full], i) =>
          (i > 0 && !/[\\/]$/.test(trail[i - 1][0]) ? '<span class="sep">' + sep + '</span>' : "") +
          '<button type="button" data-dir="' + esc(full) + '" title="' + esc(full) + '">' + esc(label) + '</button>').join("") + '</div>',
        view.drives.length > 1 ? '<div class="library-drives">' + view.drives.map((d) =>
          '<button type="button" class="' + (driveOf(d) === drive ? "on" : "") + '" data-dir="' + esc(d) + '">' + esc(d.replace(/[\\/]+$/, "")) + '</button>').join("") + '</div>' : "",
      ].join("");
      const crumbBox = nav.querySelector(".library-crumbs");
      if (crumbBox) crumbBox.scrollLeft = crumbBox.scrollWidth;
      list.innerHTML = view.entries.map((entry) => {
        const folder = entry.kind === "folder";
        return '<button type="button" class="library-picker-entry" ' + (folder ? "data-dir" : "data-pick") + '="' + esc(entry.path) + '">' +
          icon(folder ? "folder" : "file") + '<span>' + esc(entry.name) + '</span>' + (folder ? icon("chevronRight", "go") : "") + '</button>';
      }).join("") || '<div class="empty">' + t("library.emptyFolder") + '</div>';
      list.scrollTop = 0;
    } catch (err) {
      // 默认保存目录可能还没建：退回到服务端的起始目录
      if (token === request && fallback != null) return browse(fallback);
      if (token === request) showError(err.message);
    } finally {
      if (token === request) list.setAttribute("aria-busy", "false");
    }
  }

  dialog.addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (!button) return;
    if (button.dataset.picker === "cancel") dialog.close();
    if (button.dataset.picker === "browse") browse(pathInput.value.trim());
    if (button.dataset.dir) browse(button.dataset.dir, true);
    if (button.dataset.pick) {
      pathInput.value = button.dataset.pick;
      showChosen();
      list.querySelectorAll(".library-picker-entry.on").forEach((el) => el.classList.remove("on"));
      button.classList.add("on");
      send.focus();
    }
  });
  pathInput.addEventListener("input", showChosen);
  pathInput.addEventListener("keydown", (event) => {
    // 在路径框里回车是「前往」，不直接提交
    if (event.key === "Enter" && !event.isComposing && pathInput.value.trim()) { event.preventDefault(); browse(pathInput.value.trim()); }
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const path = pathInput.value.trim();
    if (!strategy && !path) { showError(t("library.pickPath")); return; }
    send.disabled = true;
    showError("");
    try {
      await submit({ path, title: form.elements.title?.value.trim() });
      dialog.close();
    } catch (err) {
      showError(err.message);
    } finally {
      send.disabled = false;
    }
  });
  dialog.addEventListener("close", () => { request++; dialog.remove(); }, { once: true });
  document.body.appendChild(dialog);
  dialog.showModal();
  showChosen();
  browse(kind === "folder" ? (initial || defaultPath) : "", false, kind === "folder" && !initial && defaultPath ? "" : null);
  return () => { if (dialog.open) dialog.close(); };
}
