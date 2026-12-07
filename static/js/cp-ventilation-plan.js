(function () {
  const wrap = document.getElementById("vent-stage-wrap");
  if (!wrap) return;
  const stage = document.getElementById("vent-stage");
  const baseImg = document.getElementById("vent-base");
  const width = Number(wrap.dataset.width || 1760);
  const height = Number(wrap.dataset.height || 1036);
  const editMode = wrap.dataset.edit === "1";
  const saveUrl = wrap.dataset.saveUrl || "";
  const csrf = wrap.dataset.csrf || "";
  const companyKey = wrap.dataset.company || "all";
  let devices = [];
  const dataEl = document.getElementById("vent-devices-data");
  if (dataEl) {
    try {
      devices = JSON.parse(dataEl.textContent || "[]");
    } catch (e) {
      devices = [];
    }
  }

  let scale = 1, tx = 0, ty = 0;
  let dragging = false, px = 0, py = 0;
  let dragDevice = null;
  const dirty = new Map();

  function applyTransform() {
    stage.style.transform = `translate(${tx}px, ${ty}px) scale(${scale})`;
  }

  function fitPlan() {
    const pad = 20;
    const sw = wrap.clientWidth - pad * 2;
    const sh = wrap.clientHeight - pad * 2;
    scale = Math.min(sw / width, sh / height);
    tx = (wrap.clientWidth - width * scale) / 2;
    ty = (wrap.clientHeight - height * scale) / 2;
    applyTransform();
    writeViewToUrl(false);
  }

  function zoomAt(factor, cx, cy) {
    const rect = wrap.getBoundingClientRect();
    const x = (cx ?? rect.left + rect.width / 2) - rect.left;
    const y = (cy ?? rect.top + rect.height / 2) - rect.top;
    const wx = (x - tx) / scale;
    const wy = (y - ty) / scale;
    const next = Math.min(6, Math.max(0.12, scale * factor));
    tx = x - wx * next;
    ty = y - wy * next;
    scale = next;
    applyTransform();
    writeViewToUrl(true);
  }

  function readViewFromUrl() {
    const q = new URLSearchParams(window.location.search);
    const s = parseFloat(q.get("vs") || "");
    const x = parseFloat(q.get("vx") || "");
    const y = parseFloat(q.get("vy") || "");
    if (Number.isFinite(s) && s > 0 && Number.isFinite(x) && Number.isFinite(y)) {
      scale = s; tx = x; ty = y;
      applyTransform();
      return true;
    }
    return false;
  }

  function writeViewToUrl() {
    const url = new URL(window.location.href);
    url.searchParams.set("vs", String(Math.round(scale * 10000) / 10000));
    url.searchParams.set("vx", String(Math.round(tx * 100) / 100));
    url.searchParams.set("vy", String(Math.round(ty * 100) / 100));
    if (editMode) url.searchParams.set("edit", "1");
    else {
      url.searchParams.delete("edit");
      if (companyKey && companyKey !== "all") url.searchParams.set("company", companyKey);
      else url.searchParams.set("company", "all");
    }
    history.replaceState(null, "", url.pathname + "?" + url.searchParams.toString());
  }

  function planBackUrl() {
    const back = new URL(window.location.href);
    back.searchParams.set("vs", String(Math.round(scale * 10000) / 10000));
    back.searchParams.set("vx", String(Math.round(tx * 100) / 100));
    back.searchParams.set("vy", String(Math.round(ty * 100) / 100));
    back.searchParams.delete("edit");
    if (companyKey && companyKey !== "all") back.searchParams.set("company", companyKey);
    else back.searchParams.set("company", "all");
    return back.pathname + "?" + back.searchParams.toString();
  }

  function deviceHref(dev) {
    const url = new URL(dev.url, window.location.origin);
    url.searchParams.set("from", planBackUrl());
    return url.pathname + "?" + url.searchParams.toString();
  }

  function placeDevices() {
    devices.forEach((dev) => {
      if (editMode) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "cp-vent-device";
        btn.style.left = dev.x + "px";
        btn.style.top = dev.y + "px";
        btn.dataset.id = String(dev.id);
        btn.setAttribute("aria-label", "Fankoil " + (dev.code || dev.label));
        btn.innerHTML = "<span>" + String(dev.label) + "</span>";
        btn.addEventListener("pointerdown", (e) => {
          e.stopPropagation();
          e.preventDefault();
          dragDevice = btn;
          btn.classList.add("is-dragging");
          btn.setPointerCapture(e.pointerId);
          px = e.clientX; py = e.clientY;
        });
        stage.appendChild(btn);
        return;
      }

      const btn = document.createElement("a");
      btn.className = "cp-vent-device" + (dev.has_bms ? " has-bms" : "");
      btn.style.left = dev.x + "px";
      btn.style.top = dev.y + "px";
      btn.dataset.id = String(dev.id);
      btn.setAttribute("aria-label", "Fankoil " + (dev.code || dev.label));
      btn.innerHTML = "<span>" + String(dev.label) + "</span>";
      if (dev.launch_url) {
        btn.href = dev.launch_url;
        btn.target = "_blank";
        btn.rel = "noopener noreferrer";
        btn.title = (dev.code || dev.label) + " · Webservis (Shift+klik: ERP detallar)";
        btn.addEventListener("click", (e) => {
          e.preventDefault();
          // Shift+click keeps internal device detail reachable after BMS is configured.
          if (e.shiftKey) {
            window.location.href = deviceHref(dev);
            return;
          }
          // Keep plan + filter in place; open stored BMS destination in a new tab.
          window.open(dev.launch_url, "_blank", "noopener,noreferrer");
        });
      } else {
        btn.href = deviceHref(dev);
      }
      stage.appendChild(btn);
    });
  }

  function refreshHrefs() {
    if (editMode) return;
    stage.querySelectorAll("a.cp-vent-device").forEach((a) => {
      const id = Number(a.dataset.id);
      const dev = devices.find((d) => d.id === id);
      if (!dev || dev.launch_url) return;
      a.href = deviceHref(dev);
    });
  }

  wrap.addEventListener("pointerdown", (e) => {
    if (dragDevice || e.target.closest(".cp-vent-device")) return;
    dragging = true;
    px = e.clientX; py = e.clientY;
    wrap.setPointerCapture(e.pointerId);
  });
  wrap.addEventListener("pointermove", (e) => {
    if (dragDevice) {
      const dx = (e.clientX - px) / scale;
      const dy = (e.clientY - py) / scale;
      let nx = parseFloat(dragDevice.style.left) + dx;
      let ny = parseFloat(dragDevice.style.top) + dy;
      nx = Math.min(width, Math.max(0, nx));
      ny = Math.min(height, Math.max(0, ny));
      dragDevice.style.left = nx + "px";
      dragDevice.style.top = ny + "px";
      dirty.set(Number(dragDevice.dataset.id), { x: nx, y: ny });
      px = e.clientX; py = e.clientY;
      return;
    }
    if (!dragging) return;
    tx += e.clientX - px;
    ty += e.clientY - py;
    px = e.clientX; py = e.clientY;
    applyTransform();
  });
  function endPointer() {
    if (dragDevice) {
      dragDevice.classList.remove("is-dragging");
      dragDevice = null;
    }
    if (dragging) {
      dragging = false;
      writeViewToUrl();
      refreshHrefs();
    }
  }
  wrap.addEventListener("pointerup", endPointer);
  wrap.addEventListener("pointercancel", endPointer);
  wrap.addEventListener(
    "wheel",
    (e) => {
      e.preventDefault();
      zoomAt(e.deltaY < 0 ? 1.12 : 1 / 1.12, e.clientX, e.clientY);
      refreshHrefs();
    },
    { passive: false }
  );

  const fitBtn = document.getElementById("vent-fit");
  const zi = document.getElementById("vent-zoom-in");
  const zo = document.getElementById("vent-zoom-out");
  const saveBtn = document.getElementById("vent-save");
  if (fitBtn) fitBtn.onclick = () => { fitPlan(); refreshHrefs(); };
  if (zi) zi.onclick = () => { zoomAt(1.2); refreshHrefs(); };
  if (zo) zo.onclick = () => { zoomAt(1 / 1.2); refreshHrefs(); };
  if (saveBtn) {
    saveBtn.onclick = async () => {
      const payload = {
        devices: Array.from(dirty.entries()).map(([id, pos]) => ({
          id, x: pos.x, y: pos.y,
        })),
      };
      const res = await fetch(saveUrl, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": csrf,
        },
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        alert("Yadda saxlama alınmadı");
        return;
      }
      window.location.href = window.location.pathname;
    };
  }

  const companySelect = document.getElementById("vent-company-select");
  if (companySelect) {
    companySelect.addEventListener("change", () => {
      const url = new URL(window.location.href);
      url.searchParams.set("company", companySelect.value || "all");
      window.location.href = url.pathname + "?" + url.searchParams.toString();
    });
  }
  document.querySelectorAll(".cp-vent-companies__item").forEach((a) => {
    a.addEventListener("click", (e) => {
      // Preserve viewport when switching company via query only.
      const url = new URL(a.href, window.location.origin);
      const cur = new URL(window.location.href);
      ["vs", "vx", "vy"].forEach((k) => {
        if (cur.searchParams.has(k)) url.searchParams.set(k, cur.searchParams.get(k));
      });
      e.preventDefault();
      window.location.href = url.pathname + "?" + url.searchParams.toString();
    });
  });

  window.addEventListener("resize", () => {
    if (!dragging && !dragDevice) fitPlan();
  });

  function boot() {
    placeDevices();
    if (!readViewFromUrl()) fitPlan();
    refreshHrefs();
  }
  if (baseImg.complete) boot();
  else baseImg.addEventListener("load", boot);
})();
