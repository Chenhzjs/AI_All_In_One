"use strict";

// Render local vector geometry only. Never insert file markup, execute scripts,
// or resolve embedded links, remote fonts or images in a drawing.
function drawingSvg(doc) {
  if (doc?.type !== "excalidraw" || !Array.isArray(doc.elements) || doc.elements.length > 5000)
    throw new Error("Unsupported drawing.");
  const svg = (name, attrs = {}) => {
    const el = document.createElementNS("http://www.w3.org/2000/svg", name);
    for (const [key, val] of Object.entries(attrs)) el.setAttribute(key, String(val));
    return el;
  };
  const valid = n => Number.isFinite(n) && Math.abs(n) <= 1e7;
  const color = (s, other) => typeof s === "string" && /^#(?:[0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})$/i.test(s) ? s : other;
  const canvas = svg("svg", {role:"img", "aria-label":"Excalidraw preview"});
  canvas.style.backgroundColor = color(doc.appState?.viewBackgroundColor, "#ffffff");
  let left = Infinity, top = Infinity, right = -Infinity, bottom = -Infinity, omitted = 0, budget = 80000;
  function include(x,y) {
    left = Math.min(left,x); top = Math.min(top,y);
    right = Math.max(right,x); bottom = Math.max(bottom,y);
  }
  for (const item of doc.elements) {
    if (!item || item.isDeleted) continue;
    const {x,y,width:w,height:h,type} = item;
    if (![x,y,w,h].every(valid) || w < 0 || h < 0) { omitted++; continue; }
    const ink = color(item.strokeColor, "#1e1e1e");
    const weight = valid(item.strokeWidth) ? Math.max(.2,Math.min(item.strokeWidth,64)) : 1;
    const g = svg("g", {stroke:ink, "stroke-width":weight, "stroke-linejoin":"round", "stroke-linecap":"round",
      fill:color(item.backgroundColor,"none"), opacity:valid(item.opacity) ? item.opacity/100 : 1});
    const a = valid(item.angle) ? item.angle : 0;
    const cx = x+w/2, cy = y+h/2;
    if (a) g.setAttribute("transform", "rotate(" + a*180/Math.PI + " " + cx + " " + cy + ")");
    if (item.strokeStyle === "dashed") g.setAttribute("stroke-dasharray", "8 6");
    if (item.strokeStyle === "dotted") g.setAttribute("stroke-dasharray", "1 5");
    if (type === "rectangle" || type === "frame") {
      g.append(svg("rect", {x,y,width:w,height:h,rx:item.roundness ? Math.min(w/5,h/5,14) : 0}));
    } else if (type === "ellipse") {
      g.append(svg("ellipse", {cx,cy,rx:w/2,ry:h/2}));
    } else if (type === "diamond") {
      g.append(svg("polygon", {points:[cx,y,x+w,cy,cx,y+h,x,cy].join(" ")}));
    } else if (type === "text" && typeof item.text === "string") {
      const lines = item.text.split("\n");
      if ((budget -= lines.length) < 0) throw new Error("Too much text.");
      const size = valid(item.fontSize) ? Math.max(1,Math.min(512,item.fontSize)) : 18;
      const step = valid(item.lineHeight) ? size*item.lineHeight : (h/lines.length || size*1.25);
      const align = item.textAlign === "center" ? "middle" : item.textAlign === "right" ? "end" : "start";
      const tx = align === "middle" ? cx : align === "end" ? x+w : x;
      const text = svg("text", {fill:ink,stroke:"none","font-size":size,"text-anchor":align,
        "font-family":item.fontFamily === 3 ? "monospace" : "system-ui, sans-serif"});
      text.style.whiteSpace = "pre";
      lines.forEach((line,i) => {
        const part = svg("tspan", {x:tx,y:y+i*step+step/2+size*.34});
        part.textContent = line;
        text.append(part);
      });
      g.append(text);
    } else if (["arrow","line","freedraw"].includes(type) && Array.isArray(item.points) && item.points.length >= 2) {
      if ((budget -= item.points.length) < 0) throw new Error("Too many segments.");
      const pts = item.points.map(p => {
        if (!Array.isArray(p) || !valid(p[0]) || !valid(p[1])) throw new Error("Invalid geometry.");
        include(x+p[0],y+p[1]);
        return [x+p[0],y+p[1]];
      });
      g.append(svg("polyline", {points:pts.join(" "),fill:"none"}));
      function tip(kind, [ex,ey], [px,py]) {
        if (!kind) return;
        const angle = Math.atan2(ey-py,ex-px), len = Math.min(20,9+weight*2,Math.hypot(ey-py,ex-px)*.7);
        const arm = d => [ex-len*Math.cos(angle+d),ey-len*Math.sin(angle+d)];
        const line = svg("polyline",{points:[arm(.45),[ex,ey],arm(-.45)].join(" "),
          "stroke-dasharray":"none",fill:kind === "triangle" ? ink : "none"});
        g.append(line);
      }
      tip(item.startArrowhead,pts[0],pts[1]);
      tip(item.endArrowhead,pts.at(-1),pts.at(-2));
    } else { omitted++; continue; }
    const dx = (w*Math.abs(Math.cos(a))+h*Math.abs(Math.sin(a)))/2;
    const dy = (h*Math.abs(Math.cos(a))+w*Math.abs(Math.sin(a)))/2;
    include(cx-dx,cy-dy); include(cx+dx,cy+dy);
    canvas.append(g);
  }
  if (!canvas.childElementCount) throw new Error("No supported shapes.");
  const width = right-left+60, height = bottom-top+60;
  canvas.setAttribute("viewBox", [left-30,top-30,width,height].join(" "));
  return {canvas,width,height,omitted};
}

async function previewDrawing(dlg, res) {
  const body = $(".file-content",dlg);
  function unavailable(message) {
    dlg._drawing?.dispose();
    body.classList.remove("drawing");
    body.textContent = message;
  }
  if (Number(res.headers.get("content-length")) > 10*1024*1024) {
    res.body?.cancel();
    return unavailable("This drawing exceeds the 10 MiB preview limit. Download it to view in Excalidraw.");
  }
  let diagram;
  try { diagram = drawingSvg(await res.json()); }
  catch {
    return unavailable("No preview available for this drawing. Download the original to view in Excalidraw.");
  }
  if (!dlg.open) return;
  if (dlg._drawing) return dlg._drawing.update(diagram);
  let {canvas,width,height} = diagram;
  body.classList.add("drawing");
  body.innerHTML = '<div class="drawing-toolbar"><span>Excalidraw · Preview</span><button class="icon-btn sm" aria-label="Zoom out">−</button><button class="btn ghost sm" title="Fit drawing" aria-label="Fit drawing">Fit</button><button class="icon-btn sm" aria-label="Zoom in">+</button></div><div class="drawing-area" tabindex="0" aria-label="Scroll drawing"></div>';
  const box = $(".drawing-area",body), [out,fit,into] = $$("button",body);
  function caption({omitted}) {
    $(".drawing-toolbar span",body).textContent = "Excalidraw · Preview" + (omitted ? " · " + omitted + " omitted" : "");
  }
  caption(diagram);
  box.append(canvas);
  let zoom = 1;
  function center() {
    return [(box.scrollLeft+box.clientWidth/2)/box.scrollWidth, (box.scrollTop+box.clientHeight/2)/box.scrollHeight];
  }
  function resize(factor, [rx,ry] = center()) {
    zoom = Math.max(1,Math.min(24,factor));
    const scale = Math.min(box.clientWidth/width,box.clientHeight/height)*zoom;
    canvas.style.width = Math.max(1,Math.floor(width*scale))+"px";
    canvas.style.height = Math.max(1,Math.floor(height*scale))+"px";
    box.scrollLeft = rx*box.scrollWidth-box.clientWidth/2;
    box.scrollTop = ry*box.scrollHeight-box.clientHeight/2;
    out.disabled = zoom <= 1;
    into.disabled = zoom >= 24;
    fit.textContent = zoom === 1 ? "Fit" : Math.round(zoom*100)+"%";
  }
  out.onclick = () => resize(zoom/1.5);
  fit.onclick = () => resize(1);
  into.onclick = () => resize(zoom*1.5);
  resize(1);
  const observer = new ResizeObserver(() => resize(zoom));
  observer.observe(box);
  dlg._drawing = {
    update(next) {
      const position = center();
      canvas.replaceWith(next.canvas);
      ({canvas,width,height} = next);
      caption(next);
      resize(zoom, position);
    },
    dispose() {
      observer.disconnect();
      delete dlg._drawing;
    }
  };
}
