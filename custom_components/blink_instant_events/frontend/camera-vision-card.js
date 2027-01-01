// Camera Vision card for Local Camera Vision: recent detections with their pictures, search in plain
// words (Pro) and "This is..." to teach a stranger's face (Pro, admins). Served by the integration.
//
//   type: custom:camera-vision-card
//   camera: camera.front_door   # optional: one camera's detections
//   limit: 12                   # optional: how many tiles (1-50)
//   title: Front door           # optional

const DOMAIN = "blink_instant_events";
const REFRESH_MS = 30000; // ponytail: polls while shown; a detection push over the websocket if this lags

const CSS = `
  ha-card { overflow: hidden; }
  .head { display: flex; align-items: center; gap: 8px; padding: 12px 16px 8px; }
  .title { flex: 1; font-size: 1.15em; font-weight: 500; }
  form { display: flex; gap: 6px; padding: 0 16px 8px; }
  input { flex: 1; min-width: 0; padding: 8px 10px; border-radius: 8px; font: inherit;
    border: 1px solid var(--divider-color); background: var(--card-background-color); color: var(--primary-text-color); }
  button { padding: 8px 12px; border-radius: 8px; border: 0; font: inherit; cursor: pointer;
    background: var(--primary-color); color: var(--text-primary-color, #fff); }
  button.flat { background: none; color: var(--primary-color); padding: 8px 4px; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 6px; padding: 0 16px 16px; }
  .tile { position: relative; aspect-ratio: 16 / 10; border-radius: 10px; overflow: hidden; cursor: pointer;
    background: var(--secondary-background-color); border: 0; padding: 0; }
  .tile img { width: 100%; height: 100%; object-fit: cover; display: block; }
  .tile .cap { position: absolute; inset: auto 0 0 0; padding: 18px 8px 6px; text-align: left;
    color: #fff; font-size: 0.8em; line-height: 1.25; background: linear-gradient(transparent, rgba(0,0,0,.75)); }
  .tile .cap b { display: block; font-weight: 500; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .empty, .note { padding: 0 16px 16px; color: var(--secondary-text-color); }
  .big { padding: 0 16px 16px; }
  .big img { width: 100%; border-radius: 10px; display: block; }
  .big .what { margin: 8px 0 4px; font-weight: 500; }
  .big .when { color: var(--secondary-text-color); font-size: 0.9em; }
  .big form { padding: 10px 0 0; }
  .big .note { padding: 8px 0 0; }
`;

function ago(iso) {
  const seconds = Math.round((Date.now() - new Date(iso)) / 1000);
  if (seconds < 60) return "just now";
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h ago`;
  return new Date(iso).toLocaleDateString(undefined, { weekday: "short", hour: "numeric", minute: "2-digit" });
}

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((child) => child != null));
  return node;
}

class CameraVisionCard extends HTMLElement {
  setConfig(config) {
    if (config.limit != null && !(config.limit >= 1 && config.limit <= 50)) throw new Error("limit is 1 to 50");
    this._config = config;
    this._query = "";
    this._open = null;
    this._note = "";
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first) this._load();
  }

  connectedCallback() {
    // Not while a search, a picture or half-typed words are showing: a refresh would replace them.
    this._timer = setInterval(() => !this._query && !this._open && !this._typing && this._load(), REFRESH_MS);
    if (this._hass) this._load();
  }

  disconnectedCallback() {
    clearInterval(this._timer);
  }

  async _load() {
    const message = { type: `${DOMAIN}/detections`, limit: this._config.limit || 12 };
    if (this._config.camera) message.camera = this._config.camera;
    if (this._query) message.query = this._query;
    try {
      const answer = await this._hass.callWS(message);
      this._pro = answer.pro;
      this._rows = answer.detections;
      this._error = "";
    } catch (err) {
      this._error = err.message || String(err);
    }
    this._render();
  }

  async _teach(row, name) {
    try {
      await this._hass.callService(DOMAIN, "enroll_face", { name, detection: row.id });
      this._note = `Learned ${name}. Their next visit says ${name}.`;
    } catch (err) {
      this._note = err.message || String(err);
    }
    this._render();
  }

  _render() {
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
    const card = el("ha-card");
    const head = el("div", { className: "head" }, el("div", { className: "title" }, this._config.title || "Camera Vision"));
    card.append(head);

    if (this._pro) {
      const input = el("input", { placeholder: 'Search: "a red car", "a delivery"', value: this._typing || this._query });
      input.oninput = () => { this._typing = input.value; };
      const form = el("form", {}, input, el("button", { type: "submit" }, "Search"));
      if (this._query) {
        form.append(el("button", { type: "button", className: "flat", onclick: () => { this._query = this._typing = ""; this._load(); } }, "Clear"));
      }
      form.onsubmit = (event) => {
        event.preventDefault();
        this._query = input.value.trim();
        this._typing = "";
        this._open = null;
        this._load();
      };
      card.append(form);
    }

    if (this._open) {
      card.append(this._detail(this._open));
    } else if (this._error) {
      card.append(el("div", { className: "empty" }, this._error));
    } else if (!this._rows) {
      card.append(el("div", { className: "empty" }, "Loading\u2026"));
    } else if (!this._rows.length) {
      card.append(el("div", { className: "empty" }, this._query ? "Nothing like that in the last 7 days." : "No detections yet."));
    } else {
      const grid = el("div", { className: "grid" });
      for (const row of this._rows) {
        const tile = el(
          "button",
          { className: "tile", title: row.summary, onclick: () => { this._open = row; this._note = ""; this._render(); } },
          el("img", { src: row.image, alt: row.summary, loading: "lazy" }),
          el("div", { className: "cap" }, el("b", {}, row.summary), `${row.camera} \u00b7 ${ago(row.created_at)}`),
        );
        grid.append(tile);
      }
      card.append(grid);
    }
    this.shadowRoot.replaceChildren(el("style", {}, CSS), card);
  }

  _detail(row) {
    const box = el(
      "div",
      { className: "big" },
      el("img", { src: row.image, alt: row.summary }),
      el("div", { className: "what" }, row.summary),
      el("div", { className: "when" }, `${row.camera} \u00b7 ${new Date(row.created_at).toLocaleString()}`),
    );
    if (row.faces_to_teach && this._hass.user?.is_admin) {
      const input = el("input", { placeholder: "Who is this?" });
      const form = el("form", {}, input, el("button", { type: "submit" }, "This is\u2026"));
      form.onsubmit = (event) => {
        event.preventDefault();
        if (input.value.trim()) this._teach(row, input.value.trim());
      };
      box.append(form);
    }
    if (this._note) box.append(el("div", { className: "note" }, this._note));
    box.append(el("button", { className: "flat", onclick: () => { this._open = null; this._render(); } }, "\u2039 Back"));
    return box;
  }

  getCardSize() {
    return 6;
  }

  static getStubConfig() {
    return { limit: 12 };
  }
}

if (!customElements.get("camera-vision-card")) {
  customElements.define("camera-vision-card", CameraVisionCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "camera-vision-card",
    name: "Camera Vision",
    description: "Recent detections from Local Camera Vision, with search and This is\u2026 (Pro)",
    preview: false,
  });
}
