/* A local, silent rig driven by a clock in PCM samples. No remote rendering endpoints. */
(() => {
  "use strict";

  function backdrop(look) {
    const dots = Array.from({length:63}, (_,i) => {
      const x = (i*73+Math.sin(i*5)*32+96)%540, y = (i*71+Math.cos(i)*24+33)%488;
      return `<circle cx="${x}" cy="${y}" r="${[1,1.4,2.2][i%3]}" opacity="${.22+.18*(i%4)}"/>`;
    }).join("");
    const star = (x,y,r) => `<path transform="translate(${x} ${y}) scale(${r})"
      d="M0-10 Q1-1 9 0Q1 1 0 10Q-1 1-9 0Q-1-1 0-10"/>`;
    const ocean = look === "cyan";
    const motif = ocean ?
      `<g fill="none" stroke="currentColor" stroke-width="1.4">
        <path d="M0 145q55-50 110 0T220 145t110 0t110 0t110 0M0 162q55-50 110 0T220 162t110 0t110 0t110 0" opacity=".22"/>
        <path d="M22 345q85-40 150 0t150 0t150 0t150 0M22 360q85-40 150 0t150 0t150 0t150 0" opacity=".53"/>
        <circle cx="432" cy="88" r="16"/><circle cx="455" cy="55" r="5"/>
        <circle cx="60" cy="200" r="13"/><circle cx="90" cy="162" r="6"/>
       </g>` :
      `<g fill="none" stroke="currentColor">
        <ellipse cx="270" cy="230" rx="246" ry="90" transform="rotate(-32 270 230)" opacity=".64"/>
        <ellipse cx="270" cy="230" rx="260" ry="99" transform="rotate(-32 270 230)" opacity=".35"/>
        <path d="m31 154 47-40 58 17-16-62 43-17m262 255 47-18 39 34" opacity=".76"/>
        </g>
        <g fill="currentColor"><circle cx="78" cy="114" r="5"/><circle cx="136" cy="131" r="4"/>
        <circle cx="120" cy="69" r="3"/><circle cx="163" cy="52" r="4"/>
        <circle cx="472" cy="289" r="6"/><circle cx="511" cy="323" r="3"/></g>
        <g transform="translate(424 108) rotate(-26)">
          <circle r="23" fill="currentColor"/>
          <ellipse rx="41" ry="7" stroke="white" stroke-width="3" fill="none"/>
        </g>`;
    return `<svg viewBox="0 0 540 488" class="scenery" aria-hidden="true" preserveAspectRatio="xMidYMid slice">
      <circle cx="270" cy="241" r="164" stroke="white" fill="white" fill-opacity=".32"/>
      <circle cx="270" cy="241" r="188" fill="none" stroke="white" opacity=".66"/>
      <g fill="white">${dots}</g>${motif}
      <g fill="white">${star(166,97,.92)}${star(456,232,1.2)}${star(376,145,.66)}
        ${star(98,295,1.1)}${star(135,318,.55)}${star(341,45,.8)}</g>
      <ellipse cx="270" cy="422" rx="190" ry="34" fill="white" opacity=".5"/>
      <ellipse cx="270" cy="414" rx="156" ry="27" stroke="#fff" fill="white" opacity=".71"/>
      </svg>`;
  }

  function sampleAt(rows, point) {
    let lo = 0, hi = rows.length;
    while (lo + 1 < hi) {
      const mid = (lo + hi) >> 1;
      if (rows[mid][0] <= point) lo = mid;
      else hi = mid;
    }
    return lo;
  }

  class Stage {
    constructor(root, spec, sample, icon) {
      this.frame = 0;
      this.root = root;
      this.spec = spec;
      this.sample = sample;
      this.icon = icon;
      const allowed = ["amber","cyan","iris"].includes(spec.look) ? spec.look : "amber";
      root.dataset.look = allowed;
      root.innerHTML = `<div class="scene">
        ${backdrop(allowed)}
        <div class="corner"><span>${icon("layers")} 本地渲染</span><span class="mono">${sample.rate} FPS</span></div>
        <studio-portrait look="${allowed}"></studio-portrait>
        <div class="motion">
          <button type="button" data-motion="nod">${icon("nod")} 点头</button>
          <button type="button" data-motion="wave">${icon("hand")} 挥手</button>
        </div></div>
        <div class="track">
          <button type="button" class="play" aria-label="播放口型样本"></button>
          <div class="line"><strong>口型样本<span>静音</span></strong>
          <input type="range" min="0" max="${sample.count-1}" step="1" value="0" aria-label="定位口型样本"></div>
          <div class="timer mono" aria-live="off"></div>
        </div>`;
      this.face = root.querySelector("studio-portrait");
      this.slider = root.querySelector("input");
      this.button = root.querySelector(".play");
      this.time = root.querySelector(".timer");
      this.button.onclick = () => this.active ? this.stop() : this.start("clip", true);
      this.slider.oninput = () => this.seek(Number(this.slider.value));
      for (const button of root.querySelectorAll("[data-motion]")) {
        button.onclick = () => this.start(button.dataset.motion);
      }
      this.paint(0);
      this.state(false);
    }

    state(active) {
      this.active = active;
      this.button.setAttribute("aria-label", active ? "暂停预览" : "播放口型样本");
      this.button.innerHTML = this.icon(active ? "pause" : "play");
      for (const btn of this.root.querySelectorAll("[data-motion]")) {
        btn.setAttribute("aria-pressed", String(active && btn.dataset.motion === this.motion));
      }
    }

    paint(point) {
      const {count, points, hz} = this.sample;
      this.point = Math.min(count - 1, Math.max(0, Math.floor(point)));
      this.slider.value = this.point;
      const speed = this.spec.speed/100, seconds = this.point / hz;
      const duration = (count / hz / speed).toFixed(2);
      this.slider.style.setProperty("--played", (100*this.point/(count-1))+"%");
      this.time.textContent = (seconds/speed).toFixed(2)+" / "+duration+" s";
      this.slider.setAttribute("aria-valuetext", this.time.textContent);
      const index = sampleAt(points, this.point);
      const [, open, smile] = points[index];
      const clip = this.motion === "clip" && this.point < count-1;
      this.face.pose(clip ? open*this.spec.mouth/100 : 0, clip ? smile : 0, seconds, this.motion);
      this.face.dataset.frame = index;
    }

    seek(point) {
      this.stop();
      this.motion = "clip";
      this.paint(point);
    }

    start(motion, resume=false) {
      const offset = resume && this.motion === motion && this.point < this.sample.count-1 ? this.point : 0;
      this.stop();
      this.motion = motion;
      this.paint(offset);
      this.state(true);
      const origin = performance.now();
      const tick = now => {
        if (!this.root.isConnected || !this.active) return;
        const point = offset + (now-origin)*this.sample.hz/1000*this.spec.speed/100;
        this.paint(point);
        if (point >= this.sample.count) {
          this.stop();
          this.face.pose(0,0,0,"idle");
        } else this.frame = requestAnimationFrame(tick);
      };
      this.frame = requestAnimationFrame(tick);
    }

    stop() {
      cancelAnimationFrame(this.frame);
      this.state(false);
    }

    release() {
      this.stop();
      this.root.replaceChildren();
    }
  }

  window.StudioStage = Stage;
})();
