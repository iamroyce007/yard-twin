"""Record a walkthrough video of the running yard twin (API on :8020) with Playwright + the installed Edge.

  python tools/demo/record_demo.py      -> docs/demo/yard-twin-demo.mp4 (+ .gif preview)
"""
from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

import imageio_ffmpeg
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs" / "demo"
BASE = "http://127.0.0.1:8020"
W, H = 1440, 860

CAPTION_JS = """(t) => { let d = document.getElementById('__cap');
  if (!d) { d = document.createElement('div'); d.id='__cap'; Object.assign(d.style, {position:'fixed', left:'50%', bottom:'26px',
    transform:'translateX(-50%)', zIndex:99999, background:'rgba(8,12,18,.86)', color:'#fff', font:'600 19px Inter,Segoe UI,sans-serif',
    padding:'10px 18px', borderRadius:'10px', border:'1px solid rgba(255,255,255,.15)', maxWidth:'80%', textAlign:'center',
    pointerEvents:'none', boxShadow:'0 6px 24px rgba(0,0,0,.4)'}); document.body.appendChild(d); }
  d.textContent = t; d.style.display = t ? 'block' : 'none'; }"""


def cap(page, text, hold=0.0):
    page.evaluate(CAPTION_JS, text)
    if hold:
        page.wait_for_timeout(int(hold * 1000))


def orbit_move(page, seconds, d_az=0.6, d_dist=1.0, target=None):
    """Smooth camera move in the 3D viewer: rotate about the target and scale the distance."""
    page.evaluate("""([sec, daz, dd, tgt]) => new Promise(res => {
      const t = window.twin, c = t.camera, ctl = t.controls; if (tgt) ctl.target.set(tgt[0], 0, -tgt[1]);
      const off = c.position.clone().sub(ctl.target), r0 = off.length(), sph = new t.camera.position.constructor();
      const az0 = Math.atan2(off.x, off.z), el = Math.asin(off.y / r0), t0 = performance.now();
      (function step(now) { const k = Math.min(1, (now - t0) / (sec * 1000)), e = k < .5 ? 2*k*k : 1 - Math.pow(-2*k + 2, 2) / 2;
        const az = az0 + daz * e, r = r0 * (1 + (dd - 1) * e);
        c.position.set(ctl.target.x + r * Math.cos(el) * Math.sin(az), ctl.target.y + r * Math.sin(el), ctl.target.z + r * Math.cos(el) * Math.cos(az));
        c.lookAt(ctl.target); ctl.update(); k < 1 ? requestAnimationFrame(step) : res(); })(performance.now()); })""",
                  [seconds, d_az, d_dist, target])


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    tmp = OUT / "_raw"
    shutil.rmtree(tmp, ignore_errors=True)
    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge", headless=False,
                              args=["--window-size=1460,960", "--enable-gpu-rasterization", "--ignore-gpu-blocklist"])
        ctx = b.new_context(viewport={"width": W, "height": H}, record_video_dir=str(tmp), record_video_size={"width": W, "height": H})
        page = ctx.new_page()

        # 1. Operations map (2D, Leaflet)
        page.goto(BASE + "/", wait_until="networkidle")
        page.wait_for_timeout(4000)
        cap(page, "Yard Twin · Oragadam — live operations map: 9,324 slots, live simulation at 60× speed", 5)
        cap(page, "Every VIN gets a slot on arrival; cars and trucks move on the yard road graph in real time", 5)
        page.mouse.move(700, 450)
        for _ in range(4):
            page.mouse.wheel(0, -240); page.wait_for_timeout(500)
        cap(page, "Zoomed in: parked cars by colour, live moves, truck loading at bays B1–B3 on the loading area", 5)
        for _ in range(4):
            page.mouse.wheel(0, 240); page.wait_for_timeout(400)
        cap(page, "Right panel: KPIs, occupancy by slot type, trucks at the bays, alerts and a what-if runner", 5)

        # 2. 3D viewer
        page.goto(BASE + "/3d", wait_until="domcontentloaded")
        page.wait_for_function("() => window.twin && window.twin.fleet && window.twin.fleet.rec.size > 1000", timeout=120000)
        page.wait_for_timeout(3000)
        cap(page, "3D digital twin — terrain, buildings, slots, lanes and every car as a 3D model in its real paint", 2)
        orbit_move(page, 8, d_az=0.9, d_dist=0.8)
        cap(page, "Orbit view: thousands of instanced cars, dual-tone roofs, live movement from the simulation", 1)
        orbit_move(page, 6, d_az=-0.5, d_dist=0.35)
        page.wait_for_timeout(1500)

        # select a parked Duster and walk through the views
        key = page.evaluate("""() => { const t = window.twin; const r = [...t.fleet.rec.values()].find(r => r.model === 'Duster' && r.info && r.info.status === 'PARKED') || [...t.fleet.rec.values()][0]; t.select(r.key); return r.key; }""")
        cap(page, "Click any car: VIN card with model, variant, paint, slot, age and price (unconfirmed values are flagged)", 5)
        page.click("button[data-view=chase]"); page.wait_for_timeout(500)
        cap(page, "Chase view follows the selected car", 4)
        page.click("button[data-view=top]"); page.wait_for_timeout(500)
        cap(page, "Top view", 4)
        page.click("button[data-view='2d']"); page.wait_for_timeout(500)
        page.evaluate("() => { window.twin.map2d.scale = 20; }")
        cap(page, "2D plan view: top-view sprites per model and paint, slots, lanes, routes", 5)
        page.evaluate("() => { window.twin.map2d.scale = 3; }")
        page.wait_for_timeout(2500)
        page.click("button[data-view=model]"); page.wait_for_timeout(1000)
        cap(page, "3D model view: dimensions from the catalogue, profile traced from the Renault configurator", 5)
        page.click("button[data-view=fsd]"); page.wait_for_timeout(500)
        cap(page, "FSD-style view: the car's surroundings as the driver-assist display would show them", 6)

        # 3. routing
        page.click("button[data-view=orbit]"); page.wait_for_timeout(800)
        page.evaluate("(k) => window.twin.select(k)", key)
        cap(page, "Route planner: shortest drivable path from the car's slot to the loading bay", 2)
        page.click("#rPlan")
        page.wait_for_timeout(5000)
        cap(page, "A* on the one-way yard graph with turning radius, speed limits and reversing — distance, time and max steer", 5)
        if page.is_enabled("#rDrive"):
            page.click("#rDrive")
            cap(page, "Drive it: the car follows the planned trajectory (speed, steering, body roll)", 10)
        page.click("button[data-view=orbit]"); page.wait_for_timeout(500)
        page.click("#rDemo")
        cap(page, "6-car demo: several cars routed at once with time-window reservations so they never collide", 10)

        # 4. layers
        page.check("input[data-layer=oneway]")
        orbit_move(page, 5, d_az=0.4, d_dist=1.8)
        cap(page, "One-way circulation plan (applied by default): 23.9 km one-way, 5.6 km two-way lanes", 5)
        page.uncheck("input[data-layer=oneway]")
        page.check("input[data-layer=graph]")
        cap(page, "Routing graph: 19,695 nodes / 32,878 edges built from the surveyed lanes and slots", 5)
        page.uncheck("input[data-layer=graph]")
        cap(page, "Cars park by FIFO order time: the next car to ship parks nearest the lorry — 12% faster truck turnaround than baseline", 6)
        cap(page, "")
        page.wait_for_timeout(800)
        ctx.close(); b.close()
    webm = next(tmp.glob("*.webm"))
    ff = imageio_ffmpeg.get_ffmpeg_exe()
    mp4 = OUT / "yard-twin-demo.mp4"
    subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(webm), "-c:v", "libx264", "-preset", "slow", "-crf", "26",
                    "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-vf", "fps=30", str(mp4)], check=True)
    gif = OUT / "yard-twin-demo-preview.gif"
    subprocess.run([ff, "-y", "-loglevel", "error", "-ss", "25", "-t", "12", "-i", str(mp4), "-vf",
                    "fps=8,scale=720:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=96[p];[b][p]paletteuse", str(gif)], check=True)
    shutil.rmtree(tmp, ignore_errors=True)
    print(mp4, round(mp4.stat().st_size / 1e6, 1), "MB;", gif, round(gif.stat().st_size / 1e6, 1), "MB")


if __name__ == "__main__":
    main()
