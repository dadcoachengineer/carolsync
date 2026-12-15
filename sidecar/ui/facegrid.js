// Draw a prop's nodes where they sit on its xLights model: grid {w, h, pts: [[node, row, col], ...]},
// buf the RGB bytes for node 1, 2, ... (null: all unlit). Shared by the live preview and the setup wizard.
const UNLIT = "#262c33";

function drawNodes(ctx, grid, cell, r, buf) {
  for (const [n, row, col] of grid.pts) {
    const o = (n - 1) * 3;
    const rgb = buf && o + 2 < buf.length ? [buf[o], buf[o + 1], buf[o + 2]] : [0, 0, 0];
    const lit = rgb[0] || rgb[1] || rgb[2];
    ctx.fillStyle = lit ? `rgb(${rgb.join(",")})` : UNLIT;
    ctx.shadowColor = ctx.fillStyle;
    ctx.shadowBlur = lit ? r * 1.5 : 0;
    ctx.beginPath();
    ctx.arc((col + 0.5) * cell, (row + 0.5) * cell, r, 0, 2 * Math.PI);
    ctx.fill();
  }
}

function bytesOf(b64) {
  const s = atob(b64), out = new Uint8Array(s.length);
  for (let i = 0; i < s.length; i++) out[i] = s.charCodeAt(i);
  return out;
}
