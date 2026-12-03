/* PlexAmp RePlay: first-run setup, sync progress and settings screens. */
(() => {
  "use strict";
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const LOGO = `<svg viewBox="0 0 64 64" aria-hidden="true"><rect width="64" height="64" rx="14" fill="#c6f432"/><path d="M32 16a16 16 0 1 1-15.2 11" fill="none" stroke="#1a0b3b" stroke-width="6" stroke-linecap="round"/><path d="M12 14v16h16z" fill="#1a0b3b"/><circle cx="32" cy="32" r="4" fill="#ff5fa2"/></svg>`;
  const TOKEN_HELP = "https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/";

  function shell(inner) {
    return `<div class="landing"><div class="logo">${LOGO}PlexAmp RePlay</div>${inner}</div>`;
  }

  /* ---------- sync progress ---------- */
  async function progress(root, ctx) {
    root.innerHTML = shell(`<h1 class="big" style="margin-top:2rem">Getting your music history…</h1>
      <p class="sub" id="ph">Starting</p>
      <div class="bar" style="height:12px;margin-top:1.4rem"><i id="pb" style="width:6%;animation:none;transition:width .6s"></i></div>
      <p class="sm" id="pc" style="margin-top:10px"></p>
      <p class="sm" style="margin-top:2rem">The first sync reads your whole Plex music history and library, so it can take a few minutes on a large library. You can leave this page open.</p>`);
    for (;;) {
      let st;
      try { st = await ctx.api("/api/sync"); } catch { await new Promise((r) => setTimeout(r, 2000)); continue; }
      const ph = root.querySelector("#ph");
      if (!ph) return; // user navigated away
      if (st.state === "error") {
        root.innerHTML = shell(`<h1 class="big" style="margin-top:2rem">Couldn't finish syncing</h1>
          <div class="msg">${esc(st.error)}</div>
          <div class="acts" style="margin-top:16px;display:flex;gap:10px;flex-wrap:wrap">
            <button class="btn" data-go="retry">Try again</button><button class="btn alt" data-go="settings">Settings</button></div>`);
        root.querySelector('[data-go="retry"]').onclick = async () => { await ctx.api("/api/sync", { method: "POST", body: "{}" }); progress(root, ctx); };
        root.querySelector('[data-go="settings"]').onclick = () => settings(root, ctx);
        return;
      }
      if (st.state === "idle" && (st.summary || st.phase === "Done")) { ctx.onDone(); return; }
      if (st.state === "idle" && !st.started_at) { ctx.onDone(); return; }
      ph.textContent = st.phase || "Working";
      const pct = st.total ? Math.max(6, Math.min(98, (st.done / st.total) * 100)) : 10;
      root.querySelector("#pb").style.width = pct + "%";
      root.querySelector("#pc").textContent = st.total ? `${st.done.toLocaleString("en-GB")} of ${st.total.toLocaleString("en-GB")}` : "";
      await new Promise((r) => setTimeout(r, 1200));
    }
  }

  /* ---------- connect wizard ---------- */
  function wizard(root, ctx, opts = {}) {
    const state = { url: "", token: "", pin: null, insecure: false, info: null, account: null };

    const start = () => {
      root.innerHTML = shell(`
        <h1 class="huge" style="margin-top:1.6rem;font-size:clamp(2.6rem,13vw,4.2rem)">Connect<br><span style="color:var(--lime)">your Plex.</span></h1>
        <p class="sub">PlexAmp RePlay only <b>reads</b> your music listening history. It never changes anything in Plex.</p>
        <div class="acts" style="margin-top:1.4rem;display:flex;flex-direction:column;gap:12px">
          <button class="btn" id="signin" style="justify-content:center">Sign in with Plex</button>
          <button class="btn alt" id="manual" style="justify-content:center">Enter server address &amp; token</button>
          ${opts.cancel ? `<button class="btn alt" id="cancel" style="justify-content:center">Cancel</button>` : ""}
        </div><div id="msg"></div>`);
      root.querySelector("#signin").onclick = signIn;
      root.querySelector("#manual").onclick = manual;
      if (opts.cancel) root.querySelector("#cancel").onclick = opts.cancel;
    };

    const say = (text, bad) => { const m = root.querySelector("#msg"); if (m) m.innerHTML = text ? `<div class="msg" ${bad ? 'role="alert"' : ""}>${esc(text)}</div>` : ""; };

    async function signIn() {
      const win = window.open("", "_blank"); // opened inside the click so pop-up blockers allow it
      try {
        const pin = await ctx.api("/api/setup/pin", { method: "POST", body: "{}" });
        state.pin = String(pin.id);
        if (win) win.location.href = pin.auth_url; else say("Allow pop-ups for this page, or use 'Enter server address & token'.", true);
        say("Waiting for you to approve in the Plex window…");
        const until = Date.now() + 5 * 60 * 1000;
        while (Date.now() < until) {
          await new Promise((r) => setTimeout(r, 2000));
          const r = await ctx.api(`/api/setup/pin?id=${state.pin}`);
          if (r.authorized) { try { win && win.close(); } catch { /* ignore */ } return pickServer(); }
        }
        say("Timed out waiting for sign-in. Please try again.", true);
      } catch (e) { try { win && win.close(); } catch { /* ignore */ } say(e.message, true); }
    }

    async function pickServer() {
      say("Looking for your servers…");
      try {
        const { servers } = await ctx.api(`/api/setup/servers?pin=${state.pin}`);
        if (!servers.length) { say("No Plex servers were found on that account. Try entering the address manually.", true); return; }
        root.innerHTML = shell(`<h1 class="big" style="margin-top:1.6rem">Choose your server</h1>
          <p class="sub">Pick the address your Plex server uses on your network.</p>
          <div class="years">${servers.map((s, i) => s.connections.slice(0, 3).map((c, j) => `
            <button class="ycard" data-url="${esc(c.url)}"><div><b style="font-size:1.3rem">${esc(s.name)}</b><small>${esc(c.url)}${c.local ? " · local" : ""}</small></div><span class="go">›</span></button>`).join("")).join("")}</div>
          <div id="msg"></div><div class="acts" style="margin-top:14px"><button class="btn alt" id="manual">Enter address manually</button></div>`);
        root.querySelectorAll("[data-url]").forEach((b) => (b.onclick = () => { state.url = b.dataset.url; test(); }));
        root.querySelector("#manual").onclick = manual;
      } catch (e) { say(e.message, true); }
    }

    function manual() {
      root.innerHTML = shell(`<h1 class="big" style="margin-top:1.6rem">Your Plex server</h1>
        <form id="f" class="form" autocomplete="off">
          <label>Server address<input name="url" inputmode="url" placeholder="http://192.168.1.10:32400" value="${esc(state.url)}" required></label>
          <label>Plex token<input name="token" type="password" placeholder="Paste your X-Plex-Token" required></label>
          <p class="sm"><a href="${TOKEN_HELP}" target="_blank" rel="noopener">How do I find my token?</a> The token stays on this server and is never shown in the browser again.</p>
          <label class="chk"><input type="checkbox" name="insecure"> Allow a self-signed HTTPS certificate</label>
          <div class="acts" style="display:flex;gap:10px;flex-wrap:wrap;margin-top:6px"><button class="btn" type="submit">Connect</button><button class="btn alt" type="button" id="back">Back</button></div>
        </form><div id="msg"></div>`);
      root.querySelector("#back").onclick = start;
      root.querySelector("#f").onsubmit = (e) => {
        e.preventDefault();
        const f = new FormData(e.target);
        state.url = f.get("url"); state.token = f.get("token"); state.insecure = !!f.get("insecure"); state.pin = null;
        test();
      };
    }

    const body = (extra = {}) => JSON.stringify({ url: state.url, token: state.token || undefined, pin: state.pin || undefined, insecure: state.insecure, ...extra });

    async function test() {
      say("Connecting…");
      try {
        state.info = await ctx.api("/api/setup/test", { method: "POST", body: body() });
        confirm();
      } catch (e) { say(e.message, true); }
    }

    function confirm() {
      const i = state.info;
      state.account = null;
      root.innerHTML = shell(`<h1 class="big" style="margin-top:1.6rem">Connected to<br><span style="color:var(--lime)">${esc(i.name)}</span></h1>
        <p class="sub">Plex ${esc(i.version || "")} · music: ${i.libraries.map((l) => esc(l.title)).join(", ")}</p>
        <p class="kicker" style="margin-top:1.4rem">Whose recap should open first?</p>
        <div class="acct" id="accts">${i.accounts.filter((a) => a.id !== 0).map((a) => `<button data-a="${a.id}">${esc(a.name)}</button>`).join("")}<button data-a="" class="on">Automatic</button></div>
        <p class="sm" style="margin-top:8px">You can switch accounts any time on the home screen. Only accounts with listening history appear there.</p>
        <div class="acts" style="margin-top:1.4rem;display:flex;gap:10px;flex-wrap:wrap"><button class="btn" id="go">Start importing</button><button class="btn alt" id="back">Back</button></div><div id="msg"></div>`);
      root.querySelectorAll("#accts button").forEach((b) => (b.onclick = () => {
        root.querySelectorAll("#accts button").forEach((x) => x.classList.remove("on")); b.classList.add("on");
        state.account = b.dataset.a ? +b.dataset.a : null;
      }));
      root.querySelector("#back").onclick = start;
      root.querySelector("#go").onclick = async () => {
        try { await ctx.api("/api/setup/save", { method: "POST", body: body({ account_id: state.account }) }); progress(root, ctx); }
        catch (e) { say(e.message, true); }
      };
    }
    start();
  }

  /* ---------- settings ---------- */
  async function settings(root, ctx) {
    const s = await ctx.api("/api/setup");
    const st = s.sync || {};
    root.innerHTML = shell(`<h1 class="big" style="margin-top:1.6rem">Settings</h1>
      <div class="list" style="margin-top:1rem">
        <div class="row"><div class="tx"><div class="t">Data source</div><div class="s">${s.source === "api" ? "Plex server (API)" : s.source === "db" ? "Plex database extract (advanced)" : "Not connected"}</div></div></div>
        ${s.plex_url ? `<div class="row"><div class="tx"><div class="t trunc">${esc(s.plex_url)}</div><div class="s">${s.from_environment ? "Set by environment variables" : "Token saved on this server"}</div></div></div>` : ""}
        <div class="row"><div class="tx"><div class="t">Automatic sync</div><div class="s">${s.sync_interval_minutes > 0 ? `Every ${s.sync_interval_minutes} minutes` : "Off"}</div></div></div>
        <div class="row"><div class="tx"><div class="t">Last sync</div><div class="s">${st.finished_at ? new Date(st.finished_at * 1000).toLocaleString("en-GB") : "Not yet this session"}${st.state === "error" ? " · " + esc(st.error) : ""}</div></div></div>
      </div>
      <div class="acts" style="margin-top:1.4rem;display:flex;gap:10px;flex-wrap:wrap">
        <button class="btn" id="sync">Sync now</button>
        <button class="btn alt" id="full">Full re-sync</button>
        ${s.from_environment ? "" : `<button class="btn alt" id="reconnect">Reconnect Plex</button>`}
        <button class="btn alt" id="back">Back</button></div>
      <p class="sm" style="margin-top:1rem">Version ${esc(s.version)}. Full re-sync re-reads your whole Plex history and rebuilds every recap.</p><div id="msg"></div>`);
    const run = async (rebuild) => { try { await ctx.api("/api/sync", { method: "POST", body: JSON.stringify({ full: rebuild, rebuild }) }); progress(root, ctx); } catch (e) { root.querySelector("#msg").innerHTML = `<div class="msg">${esc(e.message)}</div>`; } };
    root.querySelector("#sync").onclick = () => run(false);
    root.querySelector("#full").onclick = () => run(true);
    const rc = root.querySelector("#reconnect"); if (rc) rc.onclick = () => wizard(root, ctx, { cancel: () => settings(root, ctx) });
    root.querySelector("#back").onclick = ctx.onDone;
  }

  window.ReplaySetup = { wizard, progress, settings };
})();
