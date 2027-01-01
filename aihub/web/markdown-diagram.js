"use strict";

// Mermaid 13.0.0, vendored locally. Only the isolated frame parses diagram
// text. The app displays an image, never markup returned by the renderer.
(() => {
  const cache = new Map();
  let renderer;
  function frameMain() {
    mermaid.initialize({startOnLoad:false, securityLevel:"strict", htmlLabels:false,
      flowchart:{htmlLabels:false}, suppressErrorRendering:true, fontFamily:"system-ui, sans-serif"});
    let serial = 0;
    addEventListener("message", async event => {
      if (event.source !== parent || !event.ports[0]) return;
      const reply = event.ports[0];
      try {
        const {svg} = await mermaid.render("diagram" + ++serial, event.data);
        const doc = new DOMParser().parseFromString(svg, "image/svg+xml");
        const root = doc.documentElement;
        if (root.localName !== "svg") throw new Error();
        const box = root.viewBox.baseVal;
        if (box.width && box.height) {
          root.setAttribute("width", Math.ceil(box.width));
          root.setAttribute("height", Math.ceil(box.height));
        }
        reply.postMessage(new XMLSerializer().serializeToString(root));
      } catch { reply.postMessage(null); }
    });
  }
  async function start() {
    const response = await fetch("/mermaid.min.js?v=13.0.0", {credentials:"same-origin"});
    if (!response.ok || response.redirected) throw new Error();
    const library = await response.text();
    if (/<\/script/i.test(library)) throw new Error();
    const nonce = Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2,"0")).join("");
    const frame = document.createElement("iframe");
    frame.setAttribute("sandbox", "allow-scripts");
    frame.setAttribute("aria-hidden", "true");
    frame.tabIndex = -1;
    frame.style.cssText = "position:fixed;left:-20000px;top:0;width:1600px;height:900px;pointer-events:none";
    const ready = new Promise(resolve => frame.onload = () => resolve(frame));
    frame.srcdoc = `<!DOCTYPE html><meta charset="utf-8">
      <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${nonce}'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'">
      <body><script nonce="${nonce}">${library}</script><script nonce="${nonce}">(${frameMain})();</script>`;
    document.body.append(frame);
    return ready;
  }
  async function render(source) {
    if (!source.trim() || source.length > 50000) return null;
    const frame = await (renderer ||= start().catch(error => { renderer = null; throw error; }));
    return new Promise(resolve => {
      const {port1, port2} = new MessageChannel();
      function done(svg) {
        clearTimeout(timer);
        port1.close();
        resolve(svg ? "data:image/svg+xml;charset=utf-8," + encodeURIComponent(svg) : null);
      }
      const timer = setTimeout(() => done(null), 12000);
      port1.onmessage = event => done(event.data);
      frame.contentWindow.postMessage(source, "*", [port2]);
    });
  }
  function expand(image) {
    const dialog = document.createElement("dialog");
    dialog.className = "diagram-full";
    dialog.setAttribute("aria-label","Mermaid diagram");
    dialog.innerHTML = `<header><b>Mermaid</b><button aria-label="Zoom out">−</button><button>Fit</button><button aria-label="Zoom in">+</button><button>Close</button></header><div></div>`;
    const [out, fit, zoom, close] = dialog.querySelectorAll("button");
    const view = dialog.querySelector("div"), img = image.cloneNode();
    view.append(img);
    const scale = factor => { img.style.width = Math.max(80, Math.min(24000, img.width * factor)) + "px"; };
    out.onclick = () => scale(0.8);
    zoom.onclick = () => scale(1.25);
    fit.onclick = () => { img.style.width = Math.min(view.clientWidth, view.clientHeight * image.naturalWidth / image.naturalHeight) + "px"; };
    close.onclick = () => dialog.close();
    dialog.onclose = () => dialog.remove();
    document.body.append(dialog);
    dialog.showModal();
    fit.click();
  }
  const visible = new IntersectionObserver(entries => {
    for (const {target, isIntersecting} of entries) {
      if (!isIntersecting) continue;
      visible.unobserve(target);
      target.draw();
    }
  }, {rootMargin:"400px"});
  customElements.define("markdown-diagram", class extends HTMLElement {
    connectedCallback() { if (!this.started) visible.observe(this); }
    disconnectedCallback() { visible.unobserve(this); }
    async draw() {
      if (this.started) return;
      this.started = true;
      const source = this.querySelector("code").textContent, pre = this.querySelector("pre");
      const stage = this.querySelector(".diagram-stage"), toggle = this.querySelector("[data-diagram-source]");
      const open = this.querySelector("[data-diagram-expand]");
      toggle.onclick = () => {
        stage.hidden = !stage.hidden;
        pre.hidden = !stage.hidden;
        toggle.textContent = stage.hidden ? "Diagram" : "Source";
      };
      if (!cache.has(source)) {
        if (cache.size >= 24) cache.delete(cache.keys().next().value);
        cache.set(source, render(source).catch(() => { cache.delete(source); return null; }));
      }
      const url = await cache.get(source);
      const img = new Image();
      img.alt = "Mermaid diagram";
      try {
        if (!url) throw new Error();
        img.src = url;
        await img.decode();
      } catch {
        stage.textContent = "Unable to render diagram. Showing source.";
        stage.hidden = pre.hidden = false;
        toggle.hidden = open.hidden = true;
        return;
      }
      const chat = this.closest(".chat");
      const follow = chat && chat.scrollHeight - chat.clientHeight - chat.scrollTop <= 2;
      stage.replaceChildren(img);
      open.disabled = false;
      open.onclick = img.onclick = () => expand(img);
      if (follow) chat.scrollTop = chat.scrollHeight;
    }
  });
})();
