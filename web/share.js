/* RePlay share image: draws a one-page summary of the year to a canvas, ready to post.
   No dependencies and no external requests. Artwork comes from this server, so the canvas is never tainted. */
(() => {
  "use strict";

  const W = 1080, H = 1920, PAD = 72;
  const NF = new Intl.NumberFormat("en-GB");
  const fmt = (n) => NF.format(Math.round(n));
  const hours = (ms) => { const h = ms / 3600000; return h >= 100 ? fmt(h) : String(Math.round(h * 10) / 10); };
  const hash = (s) => { let h = 0; for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0; return Math.abs(h); };

  function loadImage(src) {
    return new Promise((resolve) => {
      const img = new Image();
      const timer = setTimeout(() => resolve(null), 8000);
      img.onload = () => { clearTimeout(timer); resolve(img); };
      img.onerror = () => { clearTimeout(timer); resolve(null); };
      img.src = src;
    });
  }

  function roundRect(ctx, x, y, w, h, r) {
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r);
    ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r);
    ctx.arcTo(x, y, x + w, y, r);
    ctx.closePath();
  }

  // Shorten text with an ellipsis until it fits the width (using the font already set on ctx).
  function fit(ctx, text, maxW) {
    text = String(text ?? "");
    if (ctx.measureText(text).width <= maxW) return text;
    while (text.length > 1 && ctx.measureText(text + "…").width > maxW) text = text.slice(0, -1);
    return text.trimEnd() + "…";
  }

  // Artwork if it loaded, otherwise the same coloured letter tile the app shows.
  function drawArt(ctx, img, name, x, y, size, round) {
    ctx.save();
    if (round) { ctx.beginPath(); ctx.arc(x + size / 2, y + size / 2, size / 2, 0, Math.PI * 2); ctx.closePath(); }
    else roundRect(ctx, x, y, size, size, size * 0.16);
    ctx.clip();
    if (img) {
      ctx.drawImage(img, x, y, size, size);
    } else {
      const h = hash(name || "x") % 360;
      const g = ctx.createLinearGradient(x, y, x + size, y + size);
      g.addColorStop(0, `hsl(${h} 70% 38%)`);
      g.addColorStop(1, `hsl(${(h + 50) % 360} 75% 55%)`);
      ctx.fillStyle = g;
      ctx.fillRect(x, y, size, size);
      ctx.fillStyle = "rgba(255,255,255,.9)";
      ctx.font = `900 ${size * 0.45}px ${FONT}`;
      ctx.textAlign = "center"; ctx.textBaseline = "middle";
      ctx.fillText((name || "?").trim().charAt(0).toUpperCase(), x + size / 2, y + size / 2 + size * 0.03);
    }
    ctx.restore();
  }

  let FONT = "system-ui, sans-serif";

  async function render(report, opts = {}) {
    const r = report, y = r.meta.year;
    const N = r.numbers || {}, T = r.top || {}, I = r.identity || {};
    const artists = (T.artists || []).slice(0, 5);
    const tracks = (T.tracks || []).slice(0, 5);

    FONT = getComputedStyle(document.body).fontFamily || FONT;
    if (document.fonts && document.fonts.ready) { try { await document.fonts.ready; } catch { /* draw anyway */ } }

    // Fetch all artwork up front, in parallel.
    const [artistImgs, trackImgs] = await Promise.all([
      Promise.all(artists.map((a) => (a.key ? loadImage(`/art/artist/${encodeURIComponent(a.key)}?w=160`) : null))),
      Promise.all(tracks.map((t) => (t.album_key ? loadImage(`/art/album/${encodeURIComponent(t.album_key)}?w=160`) : null))),
    ]);

    const canvas = document.createElement("canvas");
    canvas.width = W; canvas.height = H;
    const ctx = canvas.getContext("2d");

    // ---- background ----
    const bg = ctx.createLinearGradient(0, 0, W * 0.45, H);
    bg.addColorStop(0, "#240a5e"); bg.addColorStop(0.55, "#5b21b6"); bg.addColorStop(1, "#9d174d");
    ctx.fillStyle = bg; ctx.fillRect(0, 0, W, H);
    const blob = (cx, cy, rad, color) => {
      const g = ctx.createRadialGradient(cx, cy, 0, cx, cy, rad);
      g.addColorStop(0, color); g.addColorStop(1, "rgba(0,0,0,0)");
      ctx.fillStyle = g; ctx.fillRect(0, 0, W, H);
    };
    blob(W * 0.95, H * 0.05, 760, "rgba(255,95,162,.55)");
    blob(W * 0.05, H * 0.95, 820, "rgba(198,244,50,.22)");

    // ---- header ----
    ctx.save();
    ctx.translate(PAD, PAD); ctx.scale(72 / 64, 72 / 64);
    ctx.fillStyle = "#c6f432"; roundRect(ctx, 0, 0, 64, 64, 14); ctx.fill();
    ctx.strokeStyle = "#1a0b3b"; ctx.lineWidth = 6; ctx.lineCap = "round";
    ctx.stroke(new Path2D("M32 16a16 16 0 1 1-15.2 11"));
    ctx.fillStyle = "#1a0b3b"; ctx.fill(new Path2D("M12 14v16h16z"));
    ctx.fillStyle = "#ff5fa2"; ctx.beginPath(); ctx.arc(32, 32, 4, 0, Math.PI * 2); ctx.fill();
    ctx.restore();
    ctx.textAlign = "left"; ctx.textBaseline = "alphabetic";
    ctx.fillStyle = "#fff"; ctx.font = `900 44px ${FONT}`;
    ctx.fillText("RePlay", PAD + 92, PAD + 52);

    ctx.fillStyle = "rgba(255,255,255,.72)"; ctx.font = `800 32px ${FONT}`;
    ctx.fillText(r.meta.partial ? "MY YEAR SO FAR IN MUSIC" : "MY YEAR IN MUSIC", PAD, 250);
    ctx.fillStyle = "#c6f432"; ctx.font = `900 200px ${FONT}`;
    ctx.fillText(String(y), PAD - 8, 430);

    // ---- headline numbers ----
    const stats = [[fmt(N.plays || 0), "tracks played"], [hours(N.ms || 0), "hours listened"], [fmt(N.unique_artists || 0), "artists"]];
    const gap = 24, tw = (W - PAD * 2 - gap * 2) / 3, ty = 470, th = 140;
    stats.forEach(([v, label], i) => {
      const x = PAD + i * (tw + gap);
      ctx.fillStyle = "rgba(255,255,255,.14)"; roundRect(ctx, x, ty, tw, th, 30); ctx.fill();
      let size = 64; ctx.font = `900 ${size}px ${FONT}`;
      while (ctx.measureText(v).width > tw - 40 && size > 36) { size -= 4; ctx.font = `900 ${size}px ${FONT}`; }
      ctx.fillStyle = "#fff"; ctx.textAlign = "center";
      ctx.fillText(v, x + tw / 2, ty + 80);
      ctx.fillStyle = "rgba(255,255,255,.72)"; ctx.font = `700 26px ${FONT}`;
      ctx.fillText(label, x + tw / 2, ty + 118);
    });
    ctx.textAlign = "left";

    // ---- ranked lists ----
    const ROW = 84, RGAP = 8, ART = 68;
    const section = (title, top) => {
      ctx.fillStyle = "rgba(255,255,255,.72)"; ctx.font = `800 30px ${FONT}`;
      ctx.fillText(title, PAD, top + 28);
      return top + 50;
    };
    const rowBg = (top) => { ctx.fillStyle = "rgba(255,255,255,.12)"; roundRect(ctx, PAD, top, W - PAD * 2, ROW, 24); ctx.fill(); };
    const rank = (i, top) => {
      ctx.fillStyle = "#c6f432"; ctx.font = `900 38px ${FONT}`; ctx.textAlign = "center";
      ctx.fillText(String(i + 1), PAD + 44, top + ROW / 2 + 13); ctx.textAlign = "left";
    };
    const plays = (n, top) => {
      ctx.fillStyle = "#fff"; ctx.font = `900 32px ${FONT}`; ctx.textAlign = "right";
      ctx.fillText(fmt(n), W - PAD - 26, top + ROW / 2 + 2);
      ctx.fillStyle = "rgba(255,255,255,.65)"; ctx.font = `700 20px ${FONT}`;
      ctx.fillText("plays", W - PAD - 26, top + ROW / 2 + 26); ctx.textAlign = "left";
    };
    const TX = PAD + 80 + ART + 18, TXW = W - PAD - 26 - 120 - TX; // text starts after rank + art; ends before the play count

    let cy = section("TOP ARTISTS", 650);
    artists.forEach((a, i) => {
      const top = cy + i * (ROW + RGAP);
      rowBg(top); rank(i, top);
      drawArt(ctx, artistImgs[i], a.name, PAD + 80, top + (ROW - ART) / 2, ART, true);
      ctx.fillStyle = "#fff"; ctx.font = `800 32px ${FONT}`; ctx.textBaseline = "middle";
      ctx.fillText(fit(ctx, a.name, TXW), TX, top + ROW / 2);
      ctx.textBaseline = "alphabetic";
      plays(a.plays, top);
    });
    cy += artists.length * (ROW + RGAP) + 22;

    cy = section("TOP TRACKS", cy);
    tracks.forEach((t, i) => {
      const top = cy + i * (ROW + RGAP);
      rowBg(top); rank(i, top);
      drawArt(ctx, trackImgs[i], t.album || t.name, PAD + 80, top + (ROW - ART) / 2, ART, false);
      ctx.fillStyle = "#fff"; ctx.font = `800 30px ${FONT}`;
      ctx.fillText(fit(ctx, t.name, TXW), TX, top + ROW / 2 - 4);
      ctx.fillStyle = "rgba(255,255,255,.72)"; ctx.font = `600 23px ${FONT}`;
      ctx.fillText(fit(ctx, t.artist, TXW), TX, top + ROW / 2 + 26);
      plays(t.plays, top);
    });
    cy += tracks.length * (ROW + RGAP) + 12;

    // ---- identity line ----
    const g0 = I.genres && I.genres.top && I.genres.top[0];
    const bits = [
      I.personality && I.personality.title,
      g0 && g0.name,
      I.decades && I.decades.favourite ? `${I.decades.favourite}s` : null,
    ].filter(Boolean);
    let px = PAD;
    ctx.font = `800 28px ${FONT}`;
    bits.forEach((b) => {
      const text = fit(ctx, b, W - PAD * 2 - 56);
      const w = ctx.measureText(text).width + 40;
      if (px + w > W - PAD) return; // keep to one line
      ctx.fillStyle = "rgba(0,0,0,.28)"; roundRect(ctx, px, cy, w, 56, 28); ctx.fill();
      ctx.fillStyle = "#fff"; ctx.textBaseline = "middle"; ctx.fillText(text, px + 20, cy + 29); ctx.textBaseline = "alphabetic";
      px += w + 14;
    });

    // ---- footer ----
    ctx.fillStyle = "rgba(255,255,255,.55)"; ctx.font = `700 26px ${FONT}`; ctx.textAlign = "center";
    ctx.fillText("Made with RePlay, from my own Plex listening history", W / 2, H - 56);

        return new Promise((resolve, reject) => canvas.toBlob((b) => (b ? resolve({ blob: b, canvas }) : reject(new Error("Could not create the image"))), "image/png"));
  }

  window.ReplayShare = { render, W, H };
})();
